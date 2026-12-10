"""
Usage tracking in the app's own tables (schema `app`), written by the `agent_writer` login.

- try_use_free_question(): the shared daily limit for the free demo key
- record_usage(): logs tokens and estimated cost for each AI call

If the writer login isn't configured or the database is unreachable, both fall back to an
in-memory counter / no-op, so a logging problem never breaks answering questions.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

import psycopg2

from utils import config
from utils.providers.base import Usage, estimate_cost

log = logging.getLogger(__name__)

_lock = threading.Lock()
_memory_counts: dict[str, int] = {}  # fallback: date -> questions used


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _connect():
    return psycopg2.connect(**config.WRITER_CONFIG, connect_timeout=5)


def try_use_free_question(limit: int | None = None) -> tuple[bool, int]:
    """
    Atomically use one question from today's shared free allowance.
    Returns (allowed, used_today). When the limit is reached, nothing is counted.
    """
    limit = config.FREE_DAILY_LIMIT if limit is None else limit
    if limit <= 0:  # the insert below would otherwise let the first question through
        return False, free_questions_used_today()
    if config.WRITER_CONFIG:
        try:
            conn = _connect()
            try:
                with conn, conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO app.daily_free_questions AS d (usage_date, questions)
                        VALUES (%(day)s, 1)
                        ON CONFLICT (usage_date)
                        DO UPDATE SET questions = d.questions + 1
                        WHERE d.questions < %(limit)s
                        RETURNING questions
                        """,
                        {"day": _today(), "limit": limit},
                    )
                    row = cur.fetchone()
                    if row:
                        return True, row[0]
                    cur.execute("SELECT questions FROM app.daily_free_questions WHERE usage_date = %s", (_today(),))
                    return False, cur.fetchone()[0]
            finally:
                conn.close()
        except Exception as e:
            log.warning("Usage DB unavailable, counting in memory: %s", e)

    with _lock:
        used = _memory_counts.get(_today(), 0)
        if used >= limit:
            return False, used
        _memory_counts[_today()] = used + 1
        return True, used + 1


def free_questions_used_today() -> int:
    if config.WRITER_CONFIG:
        try:
            conn = _connect()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT questions FROM app.daily_free_questions WHERE usage_date = %s", (_today(),))
                    row = cur.fetchone()
                    return row[0] if row else 0
            finally:
                conn.close()
        except Exception as e:
            log.warning("Usage DB unavailable: %s", e)
    return _memory_counts.get(_today(), 0)


def record_usage(*, provider: str, model: str, job: str, own_key: bool, usage: Usage, session_id: str | None = None) -> None:
    """Best effort: logs one AI call. Never raises."""
    if not config.WRITER_CONFIG:
        return
    free = provider == "gemini" and not own_key
    try:
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app.usage_events
                        (session_id, provider, model, job, own_key, input_tokens, output_tokens, est_cost_usd)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (session_id, provider, model, job, own_key, usage.input_tokens, usage.output_tokens,
                     estimate_cost(model, usage, free=free)),
                )
        finally:
            conn.close()
    except Exception as e:
        log.warning("Could not record usage: %s", e)

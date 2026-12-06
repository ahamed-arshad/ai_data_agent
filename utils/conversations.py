"""
Saved conversations for signed-in users (schema `app`, written by the `agent_writer` login).

Every function is best effort: if the writer login isn't configured or the database is down,
they return None / [] and the chat keeps working, just without saving.
Each query that touches a conversation also checks it belongs to the user asking.
"""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager

import psycopg2

from utils import config

log = logging.getLogger(__name__)


def enabled() -> bool:
    return bool(config.WRITER_CONFIG)


@contextmanager
def _cursor():
    conn = psycopg2.connect(**config.WRITER_CONFIG, connect_timeout=5)
    try:
        with conn, conn.cursor() as cur:  # commits on success, rolls back on error
            yield cur
    finally:
        conn.close()


def _safe(default):
    """Run a database call; on any failure, log it and return `default`."""
    def wrap(fn):
        def inner(*args, **kwargs):
            if not enabled():
                return default
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                log.warning("Conversation store: %s failed: %s", fn.__name__, e)
                return default
        inner.__name__ = fn.__name__
        return inner
    return wrap


def make_title(question: str, limit: int = 60) -> str:
    text = " ".join(question.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


@_safe(None)
def upsert_user(email: str, name: str | None) -> int | None:
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO app.users (email, name) VALUES (%s, %s)
            ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name, last_seen_at = now()
            RETURNING id
            """,
            (email.lower(), name),
        )
        return cur.fetchone()[0]


@_safe({})
def get_settings(user_id: int) -> dict:
    with _cursor() as cur:
        cur.execute("SELECT settings FROM app.users WHERE id = %s", (user_id,))
        row = cur.fetchone()
        return row[0] if row else {}


@_safe(None)
def save_settings(user_id: int, settings: dict) -> None:
    with _cursor() as cur:
        cur.execute("UPDATE app.users SET settings = settings || %s::jsonb WHERE id = %s",
                    (json.dumps(settings), user_id))


@_safe(None)
def create_conversation(user_id: int, title: str, carried_summary: str | None = None) -> str | None:
    with _cursor() as cur:
        cur.execute(
            "INSERT INTO app.conversations (user_id, title, carried_summary) VALUES (%s, %s, %s) RETURNING id",
            (user_id, title, carried_summary or None),
        )
        return str(cur.fetchone()[0])


@_safe([])
def list_conversations(user_id: int, limit: int = 30) -> list[dict]:
    with _cursor() as cur:
        cur.execute(
            """
            SELECT id, title, closed, updated_at FROM app.conversations
            WHERE user_id = %s ORDER BY updated_at DESC LIMIT %s
            """,
            (user_id, limit),
        )
        return [{"id": str(i), "title": t, "closed": c, "updated_at": u} for i, t, c, u in cur.fetchall()]


@_safe(None)
def load_conversation(conversation_id: str, user_id: int) -> dict | None:
    """The conversation and its messages, or None if it isn't this user's."""
    with _cursor() as cur:
        cur.execute(
            "SELECT title, closed, summary, carried_summary FROM app.conversations WHERE id = %s AND user_id = %s",
            (conversation_id, user_id),
        )
        row = cur.fetchone()
        if not row:
            return None
        cur.execute(
            "SELECT role, kind, content, details FROM app.messages WHERE conversation_id = %s ORDER BY id",
            (conversation_id,),
        )
        messages = [{"role": r, "kind": k, "content": c, "details": d or {}} for r, k, c, d in cur.fetchall()]
        return {"id": conversation_id, "title": row[0], "closed": row[1], "summary": row[2],
                "carried_summary": row[3], "messages": messages}


@_safe(None)
def add_message(conversation_id: str, user_id: int, role: str, content: str,
                kind: str = "answer", details: dict | None = None) -> None:
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO app.messages (conversation_id, role, kind, content, details)
            SELECT c.id, %s, %s, %s, %s FROM app.conversations c WHERE c.id = %s AND c.user_id = %s
            """,
            (role, kind, content, json.dumps(details, default=str) if details else None, conversation_id, user_id),
        )
        cur.execute("UPDATE app.conversations SET updated_at = now() WHERE id = %s AND user_id = %s",
                    (conversation_id, user_id))


@_safe(None)
def close_conversation(conversation_id: str, user_id: int, summary: str | None) -> None:
    with _cursor() as cur:
        cur.execute(
            "UPDATE app.conversations SET closed = true, summary = %s, updated_at = now() WHERE id = %s AND user_id = %s",
            (summary or None, conversation_id, user_id),
        )


@_safe(None)
def delete_conversation(conversation_id: str, user_id: int) -> None:
    with _cursor() as cur:
        cur.execute("DELETE FROM app.conversations WHERE id = %s AND user_id = %s", (conversation_id, user_id))

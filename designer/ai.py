"""
Ask the AI for two schema designs (A: as uploaded, B: normalized) from a profile of the data.

The AI sees: table and column names, types DuckDB detected, simple statistics (missing, distinct,
longest text, min/max) and up to 20 sample rows per table, the same as for questions.
"""
from __future__ import annotations

from designer.model import DesignPair, check_design
from designer.verify import Check, verify
from utils.llm_pick import get_llm
from utils.providers import LLMError
from utils.uploads import UploadedData, quote
from utils.usage import record_usage


def column_stats(data: UploadedData) -> str:
    """Per column: type, missing, distinct, and the longest text or min/max number. Code, not AI."""
    lines = []
    with data._lock:
        for t in data.tables:
            lines.append(f"\nTable {t.name} ({t.rows:,} rows, from {t.source})")
            for col, dtype in t.columns:
                c, tbl = quote(col), quote(t.name)
                missing, distinct, longest, lo, hi = data.con.execute(f"""
                    SELECT COUNT(*) FILTER (WHERE {c} IS NULL), COUNT(DISTINCT {c}),
                           MAX(LENGTH(CAST({c} AS VARCHAR))), MIN({c})::VARCHAR, MAX({c})::VARCHAR
                    FROM {tbl}""").fetchone()
                lines.append(f"  - \"{col}\" {dtype}: missing {missing:,}, distinct {distinct:,}, "
                             f"longest {longest or 0} chars, min {str(lo)[:40]}, max {str(hi)[:40]}")
    return "\n".join(lines)


def design_prompt(data: UploadedData) -> str:
    quality = data.quality_report()
    findings = "\n".join(
        f"- {t['table']}: {t['duplicate_rows']:,} duplicate rows" if t["duplicate_rows"] else ""
        for t in quality).strip()
    col_findings = "\n".join(
        f"- {t['table']}.{c['column']}: {'; '.join(c['findings'])}"
        for t in quality for c in t["column_details"] if c["findings"])
    return (
        "You are a senior data engineer. Design database schemas for the uploaded data below. "
        "Base every choice on the statistics and samples; don't guess beyond them.\n\n"
        "Return two designs:\n"
        "A) as_uploaded: one table per uploaded table, the same columns (renamed to snake_case), with the right "
        "types, NOT NULL where the data has no missing values, and a primary key (an existing unique column, or "
        "add an `id` bigint column only if none exists; set its source to empty).\n"
        "   For each table, source_query = the uploaded table's name exactly. For each column, source = the "
        "uploaded column's name exactly.\n"
        "B) normalized: split repeated groups into their own tables (3NF-style) with primary keys and foreign keys. "
        "For each table, source_query = one DuckDB SELECT that fills it from the Design A tables, written as "
        "staging.<design A table name>, returning exactly that table's columns in the same order. "
        "IMPORTANT: in these queries use the Design A snake_case column names (staging tables have Design A's "
        "columns), never the original uploaded names.\n"
        "Lookup tables: SELECT ROW_NUMBER() OVER (ORDER BY ...) AS <x>_id, ... FROM (SELECT DISTINCT ... FROM "
        "staging.<t>) s. Child tables get the surrogate key by joining back to the same DISTINCT/ROW_NUMBER "
        "subquery (or by repeating it in a CTE) on the natural columns. Never put a ROW_NUMBER next to "
        "SELECT DISTINCT in the same SELECT. A foreign key must reference the parent's primary key.\n"
        "Don't use ';' or modify data.\n\n"
        "Type rules: integer or bigint for whole numbers (bigint if over 2 billion or an id); decimal with "
        "precision/scale for money and exact amounts; float for measurements; boolean; date; timestamp; varchar "
        "with a length a bit above the longest value (round up: 20, 50, 100, 255); text for long free text. "
        "Names: snake_case, no SQL reserved words (order, user, group, key, date alone are not allowed: "
        "use order_id, user_name, order_date). Give a short, specific reason for every column and table.\n\n"
        f"DATA QUALITY FINDINGS (consider them in your reasons):\n{findings}\n{col_findings or '- none'}\n\n"
        f"COLUMN STATISTICS:\n{column_stats(data)}\n\n"
        f"TABLES WITH SAMPLE ROWS:\n{data.prompt_context()}"
    )


def _ask(prompt: str, provider: str, api_key: str | None, session_id: str | None, job_name: str) -> DesignPair:
    last_error = None
    for job in ("sql", "sql_fallback"):
        try:
            llm = get_llm(job, provider, api_key)
            pair, _ = llm.structured(prompt, DesignPair)
            record_usage(provider=llm.provider, model=llm.model, job=job_name, own_key=bool(api_key),
                         usage=llm.last_usage, session_id=session_id)
            return pair
        except LLMError as e:
            last_error = e
    raise last_error


def _tidy(pair: DesignPair) -> list[str]:
    return ([f"Design A: {p}" for p in check_design(pair.as_uploaded, "A")]
            + [f"Design B: {p}" for p in check_design(pair.normalized, "B")])


def design_schemas(data: UploadedData, provider: str, api_key: str | None,
                   session_id: str | None) -> tuple[DesignPair, list[str], list[Check]]:
    """
    Both designs, tidied by code and checked against the data. If the checks find design mistakes,
    the AI gets one round to fix them (like the SQL retry). Returns (designs, problems, checks).
    """
    prompt = design_prompt(data)
    pair = _ask(prompt, provider, api_key, session_id, "design")
    problems = _tidy(pair)
    checks = verify(data, pair.as_uploaded, pair.normalized)
    failed = [c for c in checks if not c.ok]
    if problems or failed:
        feedback = "\n".join([f"- {p}" for p in problems] +
                             [f"- Design {c.design}, {c.table}: {c.check}: {c.detail}" for c in failed])
        repair = (
            f"{prompt}\n\nYOUR PREVIOUS DESIGN (JSON):\n{pair.model_dump_json()}\n\n"
            f"CHECKING IT AGAINST THE REAL DATA FOUND THESE PROBLEMS:\n{feedback}\n\n"
            "Return the corrected pair of designs. Fix design mistakes (wrong column names in load queries, "
            "keys that aren't unique, foreign keys to non-key columns, NOT NULL on columns that have gaps, "
            "lengths too short). If a problem comes from dirty data (values that don't fit any sensible type), "
            "keep the sensible type and say in that column's reason that the data needs cleaning."
        )
        try:
            fixed = _ask(repair, provider, api_key, session_id, "design_repair")
            fixed_problems = _tidy(fixed)
            fixed_checks = verify(data, fixed.as_uploaded, fixed.normalized)
            if sum(not c.ok for c in fixed_checks) + len(fixed_problems) <= len(failed) + len(problems):
                pair, problems, checks = fixed, fixed_problems, fixed_checks
        except LLMError:
            pass  # keep the first design; its problems are shown to the user
    return pair, problems, checks

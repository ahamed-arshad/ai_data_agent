"""
Check both designs against the visitor's real data, inside their private in-memory DuckDB:

Design A (staging): every value fits its type, required columns have values, keys are unique,
                    text fits its length, and foreign keys point at rows that exist.
Design B (core):    the load query from staging runs, and the same checks pass on the result.

Tables are created without constraints so every problem can be counted (not just the first one),
then dropped again. Nothing touches the visitor's own databases.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

from designer.model import Design, DTable, ordered_tables
from designer.render import col_type, create_table, q
from utils.uploads import QUERY_TIMEOUT_S, UploadedData


@dataclass
class Check:
    design: str      # "A" or "B"
    table: str
    check: str
    ok: bool
    detail: str = ""


def _run(con, sql: str, params=None):
    timer = threading.Timer(QUERY_TIMEOUT_S, con.interrupt)
    timer.start()
    try:
        return con.execute(sql, params or [])
    finally:
        timer.cancel()


def _value(con, sql: str, params=None) -> int:
    return _run(con, sql, params).fetchone()[0] or 0


def _table_checks(con, design: str, schema: str, t: DTable) -> list[Check]:
    name = f"{schema}.{q(t.name, 'duckdb')}"
    out: list[Check] = []
    for c in t.columns:
        if not c.nullable:
            n = _value(con, f"SELECT COUNT(*) FROM {name} WHERE {q(c.name, 'duckdb')} IS NULL")
            out.append(Check(design, t.name, f"{c.name} always has a value", n == 0,
                             f"{n:,} rows have no value" if n else ""))
        if c.type == "varchar" and c.length:
            n = _value(con, f"SELECT COUNT(*) FROM {name} WHERE LENGTH({q(c.name, 'duckdb')}) > {c.length}")
            out.append(Check(design, t.name, f"{c.name} fits in {c.length} characters", n == 0,
                             f"{n:,} values are longer" if n else ""))
    pk = [c.name for c in t.columns if c.primary_key]
    if pk:
        cols = ", ".join(q(c, "duckdb") for c in pk)
        n = _value(con, f"SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) n FROM {name} GROUP BY {cols} HAVING COUNT(*) > 1)")
        out.append(Check(design, t.name, f"primary key ({', '.join(pk)}) is unique", n == 0,
                         f"{n:,} duplicate keys" if n else ""))
    for c in t.columns:
        if c.unique and not (c.primary_key and len(pk) == 1):
            n = _value(con, f"SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) n FROM {name} "
                            f"WHERE {q(c.name, 'duckdb')} IS NOT NULL GROUP BY {q(c.name, 'duckdb')} HAVING COUNT(*) > 1)")
            out.append(Check(design, t.name, f"{c.name} is unique", n == 0, f"{n:,} duplicates" if n else ""))
    return out


def _fk_checks(con, design: str, schema: str, d: Design) -> list[Check]:
    out = []
    for t in d.tables:
        for c in t.columns:
            if c.references_table:
                n = _value(con, f"""
                    SELECT COUNT(*) FROM {schema}.{q(t.name, 'duckdb')} child
                    WHERE child.{q(c.name, 'duckdb')} IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM {schema}.{q(c.references_table, 'duckdb')} parent
                        WHERE parent.{q(c.references_column, 'duckdb')} = child.{q(c.name, 'duckdb')})""")
                out.append(Check(design, t.name, f"{c.name} → {c.references_table}.{c.references_column} matches",
                                 n == 0, f"{n:,} rows point at a missing {c.references_table}" if n else ""))
    return out


def verify(data: UploadedData, design_a: Design, design_b: Design) -> list[Check]:
    checks: list[Check] = []
    uploads = {t.name: t for t in data.tables}
    with data._lock:
        con = data.con
        for schema in ("core", "staging"):
            con.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        con.execute("CREATE SCHEMA staging")
        con.execute("CREATE SCHEMA core")
        try:
            # ---- Design A: load each uploaded table into its typed staging table
            for t in ordered_tables(design_a):
                src = uploads.get(t.source_query.strip().strip('"'))
                if src is None:
                    checks.append(Check("A", t.name, "comes from an uploaded table", False,
                                        f"'{t.source_query}' isn't one of your tables"))
                    continue
                con.execute(create_table(t, "duckdb", "staging", constraints=False))
                source_cols = {c.lower(): c for c, _ in src.columns}
                selects = []
                for c in t.columns:
                    original = source_cols.get(c.source.strip().strip('"').lower())
                    if original is None:
                        checks.append(Check("A", t.name, f"{c.name} comes from an uploaded column", False,
                                            f"'{c.source}' isn't a column of {src.name}"))
                        selects.append("NULL")
                        continue
                    target = col_type(c, "duckdb")
                    raw = f"NULLIF(TRIM(CAST({q(original, 'duckdb')} AS VARCHAR)), '')"
                    # Doesn't convert at all, or converts but loses digits (10.50 -> 11 in an integer column).
                    lossy = ""
                    if c.type in ("integer", "bigint"):
                        lossy = f" OR TRY_CAST({raw} AS DOUBLE) <> FLOOR(TRY_CAST({raw} AS DOUBLE))"
                    elif c.type == "decimal":
                        lossy = (f" OR ROUND(TRY_CAST({raw} AS DOUBLE), {c.scale}) <> TRY_CAST({raw} AS DOUBLE)")
                    bad = _value(con, f"SELECT COUNT(*) FROM {q(src.name, 'duckdb')} "
                                      f"WHERE {raw} IS NOT NULL AND (TRY_CAST({raw} AS {target}) IS NULL{lossy})")
                    checks.append(Check("A", t.name, f"{c.name} values fit {c.type}", bad == 0,
                                        f"{bad:,} values don't fit (clean them before loading)" if bad else ""))
                    selects.append(f"TRY_CAST({raw} AS {target})")
                _run(con, f"INSERT INTO staging.{q(t.name, 'duckdb')} SELECT {', '.join(selects)} FROM {q(src.name, 'duckdb')}")
                checks += _table_checks(con, "A", "staging", t)
            checks += _fk_checks(con, "A", "staging", design_a)

            # ---- Design B: fill each normalized table from staging with its load query
            loaded: set[str] = set()
            for t in ordered_tables(design_b):
                con.execute(create_table(t, "duckdb", "core", constraints=False))
                cols = ", ".join(q(c.name, "duckdb") for c in t.columns)
                try:
                    _run(con, f"INSERT INTO core.{q(t.name, 'duckdb')} ({cols}) {t.source_query}")
                except Exception as e:
                    checks.append(Check("B", t.name, "load query runs", False, str(e).splitlines()[0][:200]))
                    continue
                rows = _value(con, f"SELECT COUNT(*) FROM core.{q(t.name, 'duckdb')}")
                checks.append(Check("B", t.name, "load query runs", True, f"{rows:,} rows"))
                loaded.add(t.name)
                checks += _table_checks(con, "B", "core", t)
            b_loaded = Design(summary="", tables=[t for t in design_b.tables if t.name in loaded])
            checks += [c for c in _fk_checks(con, "B", "core", b_loaded)]
        finally:
            for schema in ("core", "staging"):
                con.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    return checks


def summary_markdown(checks: list[Check]) -> str:
    lines = []
    for design, title in (("A", "Design A"), ("B", "Design B")):
        mine = [c for c in checks if c.design == design]
        failed = [c for c in mine if not c.ok]
        lines.append(f"**{title}:** {len(mine) - len(failed)} of {len(mine)} checks passed.")
        lines += [f"- ❌ {c.table}: {c.check}: {c.detail}" for c in failed]
    return "\n".join(lines)

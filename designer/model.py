"""
The neutral schema design: one description of tables, columns and keys that code turns into DDL
for every database. The AI fills it in; code checks and tidies it (check_design).
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

NeutralType = Literal["integer", "bigint", "decimal", "float", "boolean", "date", "timestamp", "text", "varchar"]


class DColumn(BaseModel):
    name: str = Field(description="snake_case column name")
    type: NeutralType = Field(description="Neutral type; code maps it to each database")
    length: int = Field(0, description="For varchar: max length, from the longest value seen plus headroom. Else 0")
    precision: int = Field(0, description="For decimal: total digits (e.g. 12). Else 0")
    scale: int = Field(0, description="For decimal: digits after the point (e.g. 2). Else 0")
    nullable: bool = Field(description="True if the data has (or could reasonably have) missing values")
    primary_key: bool = Field(description="Part of this table's primary key")
    unique: bool = Field(False, description="Must be unique (and isn't already the whole primary key)")
    references_table: str = Field("", description="If a foreign key: the referenced table. Else empty")
    references_column: str = Field("", description="If a foreign key: the referenced column. Else empty")
    source: str = Field("", description="Design A only: the uploaded column this comes from, exactly as written. Else empty")
    reason: str = Field(description="One short sentence: why this type, null rule and key choice")


class DTable(BaseModel):
    name: str = Field(description="snake_case table name")
    description: str = Field(description="What one row of this table is")
    source_query: str = Field(
        description="Design A: the uploaded table's name, exactly. Design B: one DuckDB SELECT that fills this table "
                    "from the Design A tables (as staging.<table>), returning exactly this table's columns in order")
    columns: list[DColumn]
    reason: str = Field(description="Why this table exists in this design")


class Design(BaseModel):
    summary: str = Field(description="2-3 sentences describing the design")
    tables: list[DTable]


class DesignPair(BaseModel):
    as_uploaded: Design = Field(description="Design A: one typed table per uploaded table, same columns, with keys")
    normalized: Design = Field(description="Design B: normalized (3NF-style) tables with primary and foreign keys")
    tradeoffs: str = Field(description="When to choose A vs B, in 2-4 sentences")


# Words that can't safely be used unquoted as names in at least one of the target databases.
RESERVED = {
    "all", "and", "as", "asc", "between", "by", "case", "check", "column", "constraint", "create", "cross",
    "current_date", "current_time", "current_timestamp", "current_user", "default", "delete", "desc",
    "distinct", "drop", "else", "end", "exists", "false", "fetch", "for", "foreign", "from", "full", "grant",
    "group", "having", "in", "index", "inner", "insert", "interval", "into", "is", "join", "key", "left",
    "like", "limit", "not", "null", "of", "offset", "on", "or", "order", "outer", "primary", "range", "rank",
    "references", "right", "row", "rows", "select", "set", "table", "then", "to", "true", "union", "unique",
    "update", "user", "using", "values", "when", "where", "window", "with",
}

NAME_OK = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def safe_name(name: str) -> str:
    """snake_case, not a reserved word, at most 63 characters."""
    name = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_") or "col"
    if name[0].isdigit():
        name = f"c_{name}"
    if name in RESERVED:
        name = f"{name}_value"
    return name[:63]


def check_design(design: Design, kind: Literal["A", "B"]) -> list[str]:
    """Tidy names and catch structural mistakes. Returns problems that couldn't be fixed (empty = fine)."""
    problems: list[str] = []
    renames: dict[str, str] = {}
    seen_tables: set[str] = set()
    for table in design.tables:
        new = safe_name(table.name)
        while new in seen_tables:
            new += "_2"
        renames[table.name] = new
        table.name = new
        seen_tables.add(new)
        seen_cols: set[str] = set()
        for col in table.columns:
            col.name = safe_name(col.name)
            while col.name in seen_cols:
                col.name += "_2"
            seen_cols.add(col.name)
            if col.type == "varchar" and col.length <= 0:
                col.length = 255
            if col.type == "decimal":
                col.precision = min(max(col.precision, 1), 38) if col.precision else 18
                col.scale = min(max(col.scale, 0), col.precision)
            if col.primary_key:
                col.nullable = False
        if not table.columns:
            problems.append(f"{table.name}: has no columns")
        if not any(c.primary_key for c in table.columns):
            problems.append(f"{table.name}: has no primary key")

    by_name = {t.name: t for t in design.tables}
    for table in design.tables:
        for col in table.columns:
            if not col.references_table:
                col.references_column = ""
                continue
            parent = by_name.get(renames.get(col.references_table, safe_name(col.references_table)))
            if parent is None:
                problems.append(f"{table.name}.{col.name}: references a table that isn't in the design")
                col.references_table = col.references_column = ""
                continue
            col.references_table = parent.name
            target = safe_name(col.references_column) if col.references_column else ""
            keys = [c.name for c in parent.columns if c.primary_key]
            # A foreign key must point at the parent's (single-column) primary key or a unique column.
            key_like = set(keys if len(keys) == 1 else []) | {c.name for c in parent.columns if c.unique}
            if target not in key_like:
                problems.append(f"{table.name}.{col.name}: references {parent.name}.{target or '?'}, which isn't "
                                f"its primary key or a unique column (use {parent.name}'s key instead)")
                col.references_table, target = "", ""
            col.references_column = target
        if kind == "B" and not table.source_query.strip().lower().startswith(("select", "with")):
            problems.append(f"{table.name}: the load query isn't a SELECT")
    return problems


def ordered_tables(design: Design) -> list[DTable]:
    """Parents before children, so foreign keys can be created and loaded in order."""
    remaining = {t.name: t for t in design.tables}
    done: list[DTable] = []
    while remaining:
        ready = [t for t in remaining.values()
                 if all(c.references_table in (t.name, "") or c.references_table not in remaining for c in t.columns)]
        if not ready:  # a cycle: keep the given order for the rest
            ready = list(remaining.values())
        for t in ready:
            done.append(t)
            remaining.pop(t.name)
    return done

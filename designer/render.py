"""
Turn one neutral design into DDL for each database, load scripts, MongoDB validators and an ER diagram.
Every SQL statement is parsed back with SQLGlot to check it, and the column count must match the design.
Nothing here runs SQL against a real database.
"""
from __future__ import annotations

import io
import json
import textwrap
import zipfile

import sqlglot
from sqlglot import exp

from designer.model import DColumn, Design, DTable, ordered_tables

DIALECTS = {
    "postgres": "PostgreSQL",
    "mysql": "MySQL",
    "tsql": "SQL Server",
    "snowflake": "Snowflake",
    "bigquery": "BigQuery",
    "redshift": "Redshift",
    "mongodb": "MongoDB",
}
SQL_DIALECTS = [d for d in DIALECTS if d != "mongodb"]

QUOTES = {"mysql": "`{}`", "bigquery": "`{}`", "tsql": "[{}]"}  # everyone else: "name"


def q(name: str, dialect: str) -> str:
    return QUOTES.get(dialect, '"{}"').format(name)


def col_type(col: DColumn, dialect: str, indexed: bool = False) -> str:
    """Map a neutral type to the database's type. `indexed` = used in a key (some text types can't be)."""
    p, s, n = col.precision or 18, col.scale, col.length or 255
    text_key = {"mysql": "VARCHAR(255)", "tsql": "NVARCHAR(450)"}
    if col.type == "text" and indexed and dialect in text_key:
        return text_key[dialect]
    return {
        "integer": {"bigquery": "INT64", "tsql": "INT", "mysql": "INT"}.get(dialect, "INTEGER"),
        "bigint": {"bigquery": "INT64"}.get(dialect, "BIGINT"),
        "decimal": {"bigquery": f"NUMERIC({min(p, 29)}, {min(s, 9)})", "snowflake": f"NUMBER({p}, {s})",
                    "postgres": f"NUMERIC({p}, {s})"}.get(dialect, f"DECIMAL({p}, {s})"),
        "float": {"bigquery": "FLOAT64", "tsql": "FLOAT", "mysql": "DOUBLE", "snowflake": "FLOAT",
                  "duckdb": "DOUBLE"}.get(dialect, "DOUBLE PRECISION"),
        "boolean": {"bigquery": "BOOL", "tsql": "BIT"}.get(dialect, "BOOLEAN"),
        "date": "DATE",
        "timestamp": {"mysql": "DATETIME", "tsql": "DATETIME2", "snowflake": "TIMESTAMP_NTZ",
                      "bigquery": "DATETIME"}.get(dialect, "TIMESTAMP"),
        "text": {"bigquery": "STRING", "tsql": "NVARCHAR(MAX)", "redshift": "VARCHAR(65535)",
                 "snowflake": "VARCHAR", "duckdb": "VARCHAR"}.get(dialect, "TEXT"),
        "varchar": {"bigquery": f"STRING({n})", "tsql": f"NVARCHAR({min(n, 4000)})"}.get(dialect, f"VARCHAR({n})"),
    }[col.type]


def create_table(table: DTable, dialect: str, schema: str = "", constraints: bool = True) -> str:
    """One CREATE TABLE statement. constraints=False gives the plain typed table used for checking."""
    keyed = {c.name for c in table.columns if c.primary_key or c.unique or c.references_table}
    lines = [f"    {q(c.name, dialect)} {col_type(c, dialect, c.name in keyed)}{'' if c.nullable else ' NOT NULL'}"
             for c in table.columns]
    if constraints:
        enforced = " NOT ENFORCED" if dialect == "bigquery" else ""
        pk = [c.name for c in table.columns if c.primary_key]
        if pk:
            lines.append(f"    PRIMARY KEY ({', '.join(q(c, dialect) for c in pk)}){enforced}")
        if dialect != "bigquery":  # BigQuery has no UNIQUE constraint
            for c in table.columns:
                if c.unique and not (c.primary_key and len(pk) == 1):
                    lines.append(f"    UNIQUE ({q(c.name, dialect)})")
        for c in table.columns:
            if c.references_table:
                ref = f"{schema}.{c.references_table}" if schema else c.references_table
                ref_q = ".".join(q(part, dialect) for part in ref.split("."))
                lines.append(f"    FOREIGN KEY ({q(c.name, dialect)}) REFERENCES {ref_q} "
                             f"({q(c.references_column, dialect)}){enforced}")
    name = ".".join(q(part, dialect) for part in (f"{schema}.{table.name}" if schema else table.name).split("."))
    return f"CREATE TABLE {name} (\n" + ",\n".join(lines) + "\n);"


def validate_sql(statement: str, dialect: str, expected_columns: int | None = None) -> str | None:
    """Parse the statement with SQLGlot. Returns a problem, or None if it's fine."""
    try:
        parsed = sqlglot.parse_one(statement, read=dialect)
    except Exception as e:
        return f"SQLGlot couldn't parse it: {str(e).splitlines()[0][:160]}"
    if expected_columns is not None:
        found = len(list(parsed.find_all(exp.ColumnDef)))
        if found != expected_columns:
            return f"expected {expected_columns} columns, SQLGlot found {found}"
    return None


def ddl(design: Design, dialect: str, schema: str = "") -> tuple[str, list[str]]:
    """The whole design as DDL for one database, plus any validation problems."""
    statements, problems = [], []
    for table in ordered_tables(design):
        stmt = create_table(table, dialect, schema)
        problem = validate_sql(stmt, dialect, len(table.columns))
        if problem:
            problems.append(f"{table.name}: {problem}")
        comment = "\n".join(f"-- {line}" for line in textwrap.wrap(f"{table.name}: {table.description}", 100))
        statements.append(f"{comment}\n{stmt}")
    header = (f"-- {DIALECTS[dialect]} DDL generated by AI Data Agent. Review it before running it.\n"
              + ("-- BigQuery doesn't enforce keys: they're declared NOT ENFORCED, and UNIQUE isn't supported.\n"
                 if dialect == "bigquery" else "")
              + ("-- Snowflake and Redshift record keys but don't enforce them.\n"
                 if dialect in ("snowflake", "redshift") else ""))
    return header + "\n" + "\n\n".join(statements) + "\n", problems


# ------------------------------------------------------------------ load scripts (staging -> normalized)

RAW_LOAD_HINT = {
    "postgres": "COPY staging.{t} FROM '/path/to/{f}' WITH (FORMAT csv, HEADER true);",
    "redshift": "COPY staging.{t} FROM 's3://your-bucket/{f}' IAM_ROLE 'your-role-arn' CSV IGNOREHEADER 1;",
    "mysql": "LOAD DATA LOCAL INFILE '/path/to/{f}' INTO TABLE staging.{t} FIELDS TERMINATED BY ',' "
             "ENCLOSED BY '\"' IGNORE 1 LINES;",
    "tsql": "BULK INSERT staging.{t} FROM 'C:\\path\\to\\{f}' WITH (FORMAT = 'CSV', FIRSTROW = 2);",
    "snowflake": "PUT file:///path/to/{f} @%{t};  COPY INTO staging.{t} FILE_FORMAT = (TYPE = CSV SKIP_HEADER = 1);",
    "bigquery": "-- In a terminal: bq load --source_format=CSV --skip_leading_rows=1 staging.{t} ./{f}",
}


def transpile_select(query: str, dialect: str) -> tuple[str, str | None]:
    """A DuckDB SELECT (as verified) rewritten for another database."""
    try:
        return sqlglot.transpile(query, read="duckdb", write=dialect, pretty=True)[0], None
    except Exception as e:
        return query, f"couldn't translate the load query: {str(e).splitlines()[0][:160]}"


def load_script(design_a: Design, design_b: Design, dialect: str, file_names: dict[str, str]) -> tuple[str, list[str]]:
    """staging (Design A) -> core (Design B), for one database."""
    problems: list[str] = []
    out = [f"-- Load script for {DIALECTS[dialect]}: staging tables (Design A) -> normalized tables (Design B).",
           "-- Review it before running it. It was checked against your data in DuckDB.", "",
           "CREATE SCHEMA staging;", "CREATE SCHEMA core;", "", "-- 1. Staging tables (Design A)"]
    a_ddl, p = ddl(design_a, dialect, schema="staging")
    out.append(a_ddl.split("\n", 1)[1]); problems += p
    out.append("-- 2. Load your files into staging (adjust paths). One line per file:")
    for t in design_a.tables:
        hint = RAW_LOAD_HINT[dialect].format(t=q(t.name, dialect), f=file_names.get(t.source_query, f"{t.source_query}.csv"))
        out.append(hint if hint.startswith("--") else f"-- {hint}")
    out += ["", "-- 3. Normalized tables (Design B)"]
    b_ddl, p = ddl(design_b, dialect, schema="core")
    out.append(b_ddl.split("\n", 1)[1]); problems += p
    out.append("-- 4. Fill the normalized tables from staging, parents first")
    for t in ordered_tables(design_b):
        select, problem = transpile_select(t.source_query, dialect)
        if problem:
            problems.append(f"{t.name}: {problem}")
        cols = ", ".join(q(c.name, dialect) for c in t.columns)
        out.append(f"INSERT INTO {q('core', dialect)}.{q(t.name, dialect)} ({cols})\n{select};\n")
    return "\n".join(out), problems


# ------------------------------------------------------------------ MongoDB

BSON = {"integer": "int", "bigint": "long", "decimal": "decimal", "float": "double", "boolean": "bool",
        "date": "date", "timestamp": "date", "text": "string", "varchar": "string"}


def mongo_script(design: Design) -> str:
    """db.createCollection with a $jsonSchema validator per table, plus unique indexes for keys."""
    out = ["// MongoDB collections with $jsonSchema validators, generated by AI Data Agent.",
           "// Run in mongosh. Foreign keys become plain fields that store the referenced key;",
           "// MongoDB doesn't enforce them. For read-heavy apps, consider embedding small child tables.", ""]
    for t in ordered_tables(design):
        props = {}
        for c in t.columns:
            spec: dict = {"bsonType": BSON[c.type] if not c.nullable else [BSON[c.type], "null"],
                          "description": c.reason}
            if c.type == "varchar" and c.length:
                spec["maxLength"] = c.length
            if c.references_table:
                spec["description"] = f"References {c.references_table}.{c.references_column}. {c.reason}"
            props[c.name] = spec
        schema = {"$jsonSchema": {"bsonType": "object", "title": t.name,
                                  "required": [c.name for c in t.columns if not c.nullable],
                                  "properties": props}}
        out.append(f"// {t.description}")
        out.append(f"db.createCollection({json.dumps(t.name)}, {{ validator: {json.dumps(schema, indent=2)} }});")
        pk = [c.name for c in t.columns if c.primary_key]
        if pk:
            out.append(f"db.getCollection({json.dumps(t.name)}).createIndex("
                       f"{json.dumps({c: 1 for c in pk})}, {{ unique: true }});")
        for c in t.columns:
            if c.unique and not (c.primary_key and len(pk) == 1):
                out.append(f"db.getCollection({json.dumps(t.name)}).createIndex({json.dumps({c.name: 1})}, {{ unique: true }});")
        out.append("")
    return "\n".join(out)


# ------------------------------------------------------------------ ER diagram

def er_dot(design: Design) -> str:
    """Graphviz DOT for st.graphviz_chart: one box per table, an arrow per foreign key."""
    lines = ['digraph ER {', '  graph [rankdir=LR, bgcolor="transparent", fontname="Helvetica"];',
             '  node [shape=plain, fontname="Helvetica", fontsize=11];', '  edge [arrowhead=crow, arrowtail=none, color="#888888"];']
    for t in design.tables:
        rows = "".join(
            f'<tr><td align="left">{"🔑 " if c.primary_key else "🔗 " if c.references_table else ""}{c.name}</td>'
            f'<td align="left"><font color="#888888">{c.type}</font></td></tr>' for c in t.columns)
        lines.append(f'  {t.name} [label=<<table border="1" cellborder="0" cellspacing="0" cellpadding="4">'
                     f'<tr><td colspan="2" bgcolor="#e7f1fb"><b>{t.name}</b></td></tr>{rows}</table>>];')
    for t in design.tables:
        for c in t.columns:
            if c.references_table:
                lines.append(f'  {c.references_table} -> {t.name} [label="{c.name}", fontsize=9];')
    lines.append("}")
    return "\n".join(lines)


def er_mermaid(design: Design) -> str:
    out = ["erDiagram"]
    for t in design.tables:
        out.append(f"    {t.name} {{")
        for c in t.columns:
            key = " PK" if c.primary_key else " FK" if c.references_table else ""
            out.append(f"        {c.type} {c.name}{key}")
        out.append("    }")
    for t in design.tables:
        for c in t.columns:
            if c.references_table:
                out.append(f'    {c.references_table} ||--o{{ {t.name} : "{c.name}"')
    return "\n".join(out)


# ------------------------------------------------------------------ everything in one zip

def explain(design: Design, title: str) -> str:
    parts = [f"## {title}", "", design.summary, ""]
    for t in design.tables:
        parts += [f"### {t.name}", f"{t.description} {t.reason}", "",
                  "| Column | Type | Null | Key | Why |", "|---|---|---|---|---|"]
        for c in t.columns:
            key = "PK" if c.primary_key else f"FK → {c.references_table}.{c.references_column}" if c.references_table \
                else "UNIQUE" if c.unique else ""
            parts.append(f"| {c.name} | {col_type(c, 'postgres')} | {'yes' if c.nullable else 'no'} | {key} | {c.reason} |")
        parts.append("")
    return "\n".join(parts)


def bundle(design_a: Design, design_b: Design, tradeoffs: str, verification_md: str,
           file_names: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.md", "\n".join([
            "# Schema designs from AI Data Agent", "",
            "Generated SQL only: nothing was run on your databases. Review before running.", "",
            "## A or B?", tradeoffs, "", explain(design_a, "Design A: as uploaded"),
            explain(design_b, "Design B: normalized"), "## Checked against your data", verification_md]))
        for key, design in (("a_as_uploaded", design_a), ("b_normalized", design_b)):
            for d in SQL_DIALECTS:
                z.writestr(f"{key}/{d}.sql", ddl(design, d)[0])
            z.writestr(f"{key}/mongodb.js", mongo_script(design))
            z.writestr(f"{key}/er_diagram.mmd", er_mermaid(design))
        for d in SQL_DIALECTS:
            z.writestr(f"load_scripts/{d}_staging_to_normalized.sql", load_script(design_a, design_b, d, file_names)[0])
    return buf.getvalue()

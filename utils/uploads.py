"""
Uploaded files (CSV, TSV, Excel, Parquet) as a private in-memory DuckDB database for one visitor.

- Each file becomes a table (each Excel sheet becomes its own table).
- After loading, the database is locked: no reading files or websites, no writing files, no
  extensions, and the settings that enforce this can't be changed back.
- Nothing is written to disk except a temporary copy while loading, deleted right after.
- quality_report() profiles the data: missing values, duplicates, numbers or dates stored as text,
  values that differ only by case or spaces, outliers, likely key columns.

Same interface as utils.database.DatabaseUtil, so the agent can use either one.
"""
from __future__ import annotations

import io
import re
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import pandas as pd

MAX_FILES = 5
MAX_FILE_MB = 10  # free hosting has ~1 GB RAM shared by all visitors
SAMPLE_ROWS = 20          # rows per table shown to the AI (the privacy note says "up to 20")
MAX_CELL_CHARS = 80       # long text cells are cut in the AI's sample
QUERY_TIMEOUT_S = 15
SUPPORTED = (".csv", ".tsv", ".txt", ".parquet", ".xlsx")


class UploadError(Exception):
    """A problem with an uploaded file; the message is safe to show."""


@dataclass
class TableInfo:
    name: str
    source: str            # file name (and sheet)
    rows: int
    columns: list[tuple[str, str]] = field(default_factory=list)  # (name, type)


def table_name_for(label: str, taken: set[str]) -> str:
    """'Sales 2024 (Q1).csv' -> 'sales_2024_q1'; unique within this upload."""
    base = re.sub(r"[^a-z0-9]+", "_", Path(label).stem.lower()).strip("_") or "data"
    if base[0].isdigit():
        base = f"t_{base}"
    name, n = base[:50], 2
    while name in taken:
        name, n = f"{base[:46]}_{n}", n + 1
    return name


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _cell(value) -> str:
    text = "NULL" if value is None else str(value)
    return text if len(text) <= MAX_CELL_CHARS else text[: MAX_CELL_CHARS - 1] + "…"


class UploadedData:
    dialect = "DuckDB"

    def __init__(self, files: list[tuple[str, bytes]], max_rows: int = 50):
        if not files:
            raise UploadError("Choose at least one file.")
        if len(files) > MAX_FILES:
            raise UploadError(f"Upload at most {MAX_FILES} files at a time.")
        self.max_rows = max_rows
        self._lock = threading.Lock()
        self.con = duckdb.connect(":memory:", config={"threads": 2, "memory_limit": "150MB"})
        self.tables: list[TableInfo] = []
        try:
            for name, data in files:
                self._load(name, data)
        finally:
            # Lock it down before anyone can run a query, even if a file failed to load.
            self.con.execute("SET enable_external_access = false")
            self.con.execute("SET lock_configuration = true")
        if not self.tables:
            raise UploadError("None of the files had any data.")
        self.file_names = [name for name, _ in files]
        self.description = "the user's uploaded data: " + ", ".join(
            f"{t.name} ({t.rows:,} rows, from {t.source})" for t in self.tables)
        self._context: str | None = None
        self._quality: list[dict] | None = None

    # ------------------------------------------------------------------ loading

    def _load(self, name: str, data: bytes) -> None:
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED:
            raise UploadError(f"{name}: unsupported file type. Use CSV, TSV, Excel (.xlsx) or Parquet.")
        if len(data) > MAX_FILE_MB * 1024 * 1024:
            raise UploadError(f"{name} is larger than {MAX_FILE_MB} MB.")
        if not data.strip():
            raise UploadError(f"{name} is empty.")
        taken = {t.name for t in self.tables}
        try:
            if suffix == ".xlsx":
                sheets = pd.read_excel(io.BytesIO(data), sheet_name=None)
                for sheet, frame in sheets.items():
                    if frame.empty:
                        continue
                    label = name if len(sheets) == 1 else f"{Path(name).stem}_{sheet}"
                    table = table_name_for(label, taken)
                    self.con.register("_upload_frame", frame)
                    self.con.execute(f"CREATE TABLE {quote(table)} AS SELECT * FROM _upload_frame")
                    self.con.unregister("_upload_frame")
                    self._record(table, name if len(sheets) == 1 else f"{name}, sheet {sheet}")
                    taken.add(table)
                return
            # CSV / TSV / Parquet: DuckDB reads a temporary copy, which is deleted right after.
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / f"upload{suffix}"
                path.write_bytes(data)
                reader = "read_parquet(?)" if suffix == ".parquet" else "read_csv(?, sample_size = -1)"
                table = table_name_for(name, taken)
                self.con.execute(f"CREATE TABLE {quote(table)} AS SELECT * FROM {reader}", [str(path)])
                self._record(table, name)
        except UploadError:
            raise
        except Exception as e:
            first_line = str(e).splitlines()[0] if str(e) else type(e).__name__
            raise UploadError(f"Couldn't read {name}: {first_line[:200]}") from None

    def _record(self, table: str, source: str) -> None:
        rows = self.con.execute(f"SELECT COUNT(*) FROM {quote(table)}").fetchone()[0]
        if rows == 0:
            self.con.execute(f"DROP TABLE {quote(table)}")
            return
        cols = self.con.execute(
            "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
            [table],
        ).fetchall()
        self.tables.append(TableInfo(table, source, rows, cols))

    # ------------------------------------------------------------------ agent interface

    sql_rules = (
        "- Use the table names exactly as listed (no schema prefix).\n"
        "- Wrap column names that contain spaces, capitals or symbols in double quotes, exactly as listed.\n"
        "- Use the exact category values shown in the sample data.\n"
    )

    def prompt_context(self) -> str:
        """Tables, columns, types and up to 20 sample rows each: what the AI sees."""
        if self._context is None:
            parts = ["Database: the user's uploaded files (DuckDB)"]
            with self._lock:
                for t in self.tables:
                    parts.append(f"\nTable: {t.name}  (from {t.source}, {t.rows:,} rows)")
                    parts += [f"  Column: {c}, Data Type: {d}" for c, d in t.columns]
                    cur = self.con.execute(f"SELECT * FROM {quote(t.name)} LIMIT {SAMPLE_ROWS}")
                    parts.append("  Sample Data:")
                    parts.append("    " + " | ".join(c for c, _ in t.columns))
                    parts += ["    " + " | ".join(_cell(v) for v in row) for row in cur.fetchall()]
            self._context = "\n".join(parts)
        return self._context

    def execute_sql(self, query: str) -> str:
        """Run a query (stopped after 15 s) and return text, or 'ERROR: ...'."""
        with self._lock:
            timer = threading.Timer(QUERY_TIMEOUT_S, self.con.interrupt)
            timer.start()
            try:
                cur = self.con.execute(query)
                if cur.description is None:
                    return "Query executed. No rows returned."
                headers = [c[0] for c in cur.description]
                rows = cur.fetchmany(self.max_rows + 1)
            except duckdb.InterruptException:
                return f"ERROR: the query took longer than {QUERY_TIMEOUT_S} seconds and was stopped."
            except Exception as e:
                return f"ERROR: {str(e).splitlines()[0] if str(e) else type(e).__name__}"
            finally:
                timer.cancel()
        truncated = len(rows) > self.max_rows
        rows = rows[: self.max_rows]
        lines = [" | ".join(headers)] + [" | ".join(str(v) for v in row) for row in rows]
        if not rows:
            lines.append("(no rows)")
        if truncated:
            lines.append(f"... (truncated to first {self.max_rows} rows)")
        return "\n".join(lines)

    def fetch_frame(self, query: str, limit: int = 10_000) -> pd.DataFrame:
        """The full result (up to `limit` rows) as a DataFrame, for charts and CSV downloads. Raises on errors."""
        with self._lock:
            timer = threading.Timer(QUERY_TIMEOUT_S, self.con.interrupt)
            timer.start()
            try:
                cur = self.con.execute(query)
                headers = [c[0] for c in cur.description]
                rows = cur.fetchmany(limit + 1)
            finally:
                timer.cancel()
        frame = pd.DataFrame(rows[:limit], columns=headers)
        frame.attrs["truncated"] = len(rows) > limit
        return frame

    # ------------------------------------------------------------------ data quality

    def quality_report(self) -> list[dict]:
        """One entry per table: size, duplicate rows, and a list of findings per column."""
        if self._quality is None:
            with self._lock:
                self._quality = [self._profile(t) for t in self.tables]
        return self._quality

    def _profile(self, t: TableInfo) -> dict:
        q = quote(t.name)
        all_cols = ", ".join(quote(c) for c, _ in t.columns)
        duplicates = self.con.execute(
            f"SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) AS n FROM {q} GROUP BY {all_cols} HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        columns = [self._profile_column(t, c, d) for c, d in t.columns]
        issues = sum(len(c["findings"]) for c in columns)
        return {"table": t.name, "source": t.source, "rows": t.rows, "columns": len(t.columns),
                "duplicate_rows": int(duplicates), "issues": issues, "column_details": columns}

    def _profile_column(self, t: TableInfo, column: str, dtype: str) -> dict:
        q, c = quote(t.name), quote(column)
        is_text = dtype.upper() in ("VARCHAR", "TEXT") or dtype.upper().startswith("VARCHAR")
        is_number = any(k in dtype.upper() for k in ("INT", "DOUBLE", "FLOAT", "DECIMAL", "REAL", "NUMERIC"))
        blank = f" OR TRIM({c}) = ''" if is_text else ""
        missing, distinct = self.con.execute(
            f"SELECT COUNT(*) FILTER (WHERE {c} IS NULL{blank}), COUNT(DISTINCT {c}) FROM {q}"
        ).fetchone()
        filled = t.rows - missing
        findings: list[str] = []

        if missing:
            findings.append(f"{missing:,} missing ({missing / t.rows:.1%})")
        if filled and distinct == 1:
            findings.append("same value in every row")

        if is_text and filled:
            as_num, as_date, padded, variants = self.con.execute(f"""
                SELECT COUNT(TRY_CAST(REPLACE(TRIM({c}), ',', '') AS DOUBLE)),
                       COUNT(TRY_CAST(TRIM({c}) AS DATE)),
                       COUNT(*) FILTER (WHERE {c} <> TRIM({c})),
                       COUNT(DISTINCT {c}) - COUNT(DISTINCT LOWER(TRIM({c})))
                FROM {q} WHERE {c} IS NOT NULL AND TRIM({c}) <> ''
            """).fetchone()
            if as_num >= 0.9 * filled:
                findings.append("numbers stored as text" + (f" ({filled - as_num:,} values aren't numbers)" if as_num < filled else ""))
            elif as_date >= 0.9 * filled:
                findings.append("dates stored as text" + (f" ({filled - as_date:,} values aren't dates)" if as_date < filled else ""))
            if padded:
                findings.append(f"{padded:,} values have extra spaces at the start or end")
            if variants > 0:
                findings.append(f"{variants:,} values differ only by upper/lower case or spaces (e.g. 'Delhi' vs 'delhi ')")

        if is_number and filled >= 8:
            q1, q3, negatives = self.con.execute(
                f"SELECT QUANTILE_CONT({c}, 0.25), QUANTILE_CONT({c}, 0.75), COUNT(*) FILTER (WHERE {c} < 0) FROM {q}"
            ).fetchone()
            if q1 is not None and q3 is not None and q3 > q1:
                spread = q3 - q1
                outliers = self.con.execute(
                    f"SELECT COUNT(*) FROM {q} WHERE {c} < ? OR {c} > ?", [q1 - 3 * spread, q3 + 3 * spread]
                ).fetchone()[0]
                if outliers:
                    findings.append(f"{outliers:,} unusually large or small values")
            if negatives:
                findings.append(f"{negatives:,} negative values")

        key_like = missing == 0 and distinct == t.rows and t.rows > 1
        return {"column": column, "type": dtype, "missing": int(missing), "distinct": int(distinct),
                "unique": key_like, "findings": findings}

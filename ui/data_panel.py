"""The data picker (demo database or your own files), the uploader and the data quality card."""
from __future__ import annotations

from collections.abc import Callable

import pandas as pd
import streamlit as st

from utils.uploads import MAX_FILE_MB, MAX_FILES, SAMPLE_ROWS, UploadedData, UploadError

DATA_CHOICES = {"demo": ":material/local_taxi: Demo: ride-hailing data", "files": ":material/upload_file: My files"}
PRIVACY_NOTE = (f":material/shield: Column names and up to {SAMPLE_ROWS} sample rows per table are sent to the AI. "
                "Files aren't stored: they live in this browser tab's memory and disappear when you close it.")


def _signature(files) -> tuple:
    return tuple((f.name, f.size, f.file_id) for f in files)


def uploaded_data(on_change: Callable[[], None]) -> UploadedData | None:
    """Show the uploader; return the visitor's files as a locked DuckDB database (or None)."""
    ss = st.session_state
    files = st.file_uploader(
        f"Upload CSV, TSV, Excel or Parquet (up to {MAX_FILES} files, {MAX_FILE_MB} MB each)",
        type=["csv", "tsv", "txt", "xlsx", "parquet"], accept_multiple_files=True, key="uploads",
    )
    st.caption(PRIVACY_NOTE)
    if not files:
        ss.pop("upload_sig", None)
        ss.pop("uploaded_data", None)
        return None

    sig = _signature(files)
    if ss.get("upload_sig") != sig:
        ss.upload_sig = sig
        ss.uploaded_data = None
        ss.upload_error = None
        try:
            with st.spinner("Loading your files and checking data quality..."):
                data = UploadedData([(f.name, f.getvalue()) for f in files])
                data.quality_report()  # profile once, now, so later reruns are instant
            ss.uploaded_data = data
            ss.quality_open = True
        except UploadError as e:
            ss.upload_error = str(e)
        on_change()  # new data: start a fresh chat

    if ss.get("upload_error"):
        st.error(ss.upload_error, icon=":material/error:")
        return None
    return ss.get("uploaded_data")


def render_quality(data: UploadedData) -> None:
    """The data quality card: one section per table."""
    ss = st.session_state
    report = data.quality_report()
    total_issues = sum(t["issues"] + (1 if t["duplicate_rows"] else 0) for t in report)
    label = ("Data quality check: looks clean" if not total_issues
             else f"Data quality check: {total_issues} thing{'s' if total_issues != 1 else ''} to look at")
    with st.expander(label, icon=":material/fact_check:", expanded=ss.pop("quality_open", False)):
        for table in report:
            st.markdown(f"**`{table['table']}`** · from {table['source']}")
            a, b, c = st.columns(3)
            a.metric("Rows", f"{table['rows']:,}")
            b.metric("Columns", table["columns"])
            c.metric("Duplicate rows", f"{table['duplicate_rows']:,}")
            rows = [{
                "Column": col["column"],
                "Type": col["type"],
                "Missing": col["missing"],
                "Distinct": col["distinct"],
                "Findings": "; ".join(col["findings"]) or ("unique in every row (could be a key)" if col["unique"] else "OK"),
            } for col in table["column_details"]]
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption("Findings are hints, not errors: the agent still answers questions on the data as it is.")

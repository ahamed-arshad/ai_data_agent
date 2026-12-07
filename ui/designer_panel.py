"""The Schema Designer screen: two designs, checks against the data, ER diagrams, DDL and downloads."""
from __future__ import annotations

from collections.abc import Callable

import pandas as pd
import streamlit as st

from designer.ai import design_schemas
from designer.model import Design
from designer.render import DIALECTS, SQL_DIALECTS, bundle, col_type, ddl, er_dot, load_script, mongo_script
from designer.verify import Check, summary_markdown
from utils.providers import LLMError
from utils.uploads import UploadedData

EXT = {d: "sql" for d in SQL_DIALECTS} | {"mongodb": "js"}


def _file_names(data: UploadedData) -> dict[str, str]:
    """Design A table name -> the uploaded file it came from, for the load-script hints."""
    return {t.name: t.source.split(",")[0] for t in data.tables}


def _script(design: Design, dialect: str) -> tuple[str, list[str]]:
    return (mongo_script(design), []) if dialect == "mongodb" else ddl(design, dialect)


def _design_tab(design: Design, key: str, label: str, checks: list[Check]) -> None:
    st.markdown(design.summary)
    mine = [c for c in checks if c.design == key]
    failed = [c for c in mine if not c.ok]
    if failed:
        st.warning(f"{len(mine) - len(failed)} of {len(mine)} checks passed against your data. "
                   "See what to fix below.", icon=":material/rule:")
    else:
        st.success(f"All {len(mine)} checks passed against your data.", icon=":material/verified:")
    with st.expander("Checks against your data", icon=":material/fact_check:", expanded=bool(failed)):
        st.dataframe(pd.DataFrame([{"": "✅" if c.ok else "❌", "Table": c.table, "Check": c.check, "Detail": c.detail}
                                   for c in sorted(mine, key=lambda c: c.ok)]), hide_index=True, width="stretch")

    st.markdown("**ER diagram**")
    st.graphviz_chart(er_dot(design), width="stretch")

    with st.expander("Why each table and column", icon=":material/lightbulb:"):
        for t in design.tables:
            st.markdown(f"**`{t.name}`**: {t.description} {t.reason}")
            st.dataframe(pd.DataFrame([{
                "Column": c.name, "Type": col_type(c, "postgres"), "Null": "yes" if c.nullable else "no",
                "Key": "PK" if c.primary_key else f"FK → {c.references_table}" if c.references_table
                else "UNIQUE" if c.unique else "",
                "Why": c.reason} for c in t.columns]), hide_index=True, width="stretch")

    dialect = st.segmented_control("Database", options=list(DIALECTS), format_func=DIALECTS.get, default="postgres",
                                   required=True, key=f"dialect_{key}")
    script, problems = _script(design, dialect)
    for p in problems:
        st.error(f"SQLGlot check: {p}", icon=":material/error:")
    if not problems and dialect != "mongodb":
        st.caption(":material/check_circle: Parsed back with SQLGlot: valid syntax, every column present.")
    st.code(script, language="javascript" if dialect == "mongodb" else "sql")
    st.download_button(f"Download {DIALECTS[dialect]} script", data=script,
                       file_name=f"design_{key.lower()}_{dialect}.{EXT[dialect]}", icon=":material/download:",
                       key=f"dl_{key}_{dialect}")


def render_designer(data: UploadedData | None, provider: str, api_key: str | None, session_id: str,
                    check_allowed: Callable[[], str | None]) -> None:
    ss = st.session_state
    st.caption("Upload data and get ready-to-run DDL for 7 databases: an as-uploaded design and a normalized one, "
               "each checked against your data. It only writes SQL: nothing runs on your databases.")
    if data is None:
        st.info("Upload a file above to design a schema for it.", icon=":material/upload_file:")
        return

    sig = ss.get("upload_sig")
    current = ss.get("design") if ss.get("design", {}).get("sig") == sig else None
    if st.button("Design my schema" if current is None else "Design again", type="primary",
                 icon=":material/schema:"):
        reason = check_allowed()
        if reason:
            st.warning(reason)
            return
        try:
            with st.spinner("Designing both schemas and checking them against your data (10-60 s)..."):
                pair, problems, checks = design_schemas(data, provider, api_key, session_id)
            current = ss.design = {"sig": sig, "pair": pair, "problems": problems, "checks": checks}
        except LLMError as e:
            st.error(str(e))
            return
    if current is None:
        return

    pair, checks = current["pair"], current["checks"]
    for p in current["problems"]:
        st.warning(p, icon=":material/warning:")
    st.info(pair.tradeoffs, title="A or B?", icon=":material/compare_arrows:")

    tab_a, tab_b, tab_load = st.tabs(["Design A: as uploaded", "Design B: normalized", "Load scripts"])
    with tab_a:
        _design_tab(pair.as_uploaded, "A", "as uploaded", checks)
    with tab_b:
        _design_tab(pair.normalized, "B", "normalized", checks)
    with tab_load:
        st.markdown("Creates `staging` (Design A) and `core` (Design B), shows how to load your files into "
                    "staging, then fills the normalized tables from staging. These queries ran against your data "
                    "in DuckDB, and SQLGlot translated them for each database.")
        dialect = st.segmented_control("Database", options=SQL_DIALECTS, format_func=DIALECTS.get, default="postgres",
                                       required=True, key="dialect_load")
        script, problems = load_script(pair.as_uploaded, pair.normalized, dialect, _file_names(data))
        for p in problems:
            st.error(p, icon=":material/error:")
        st.code(script, language="sql")
        st.download_button("Download load script", data=script, file_name=f"load_{dialect}.sql",
                           icon=":material/download:", key=f"dl_load_{dialect}")

    st.download_button(
        "Download everything (.zip)", type="primary", icon=":material/folder_zip:",
        data=bundle(pair.as_uploaded, pair.normalized, pair.tradeoffs, summary_markdown(checks), _file_names(data)),
        file_name="schema_designs.zip", mime="application/zip", key="dl_zip",
    )

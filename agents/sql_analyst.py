import os
import re
import sys
from functools import lru_cache

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from utils.config import DB_CONFIG
from utils.database import DatabaseUtil
from utils.llm_pick import get_llm
from utils.providers import LLM, LLMError
from utils.usage import record_usage
from models.schema import AgentSchema


@lru_cache(maxsize=1)
def get_db() -> DatabaseUtil:
    return DatabaseUtil(DB_CONFIG)


def _run_settings(config: RunnableConfig | None) -> tuple[str | None, str | None]:
    """(api_key, session_id) from the run config. The key is never put in the graph state."""
    configurable = (config or {}).get("configurable", {})
    return configurable.get("api_key"), configurable.get("session_id")


def _log(llm: LLM, job: str, api_key: str | None, session_id: str | None) -> None:
    record_usage(provider=llm.provider, model=llm.model, job=job, own_key=bool(api_key),
                 usage=llm.last_usage, session_id=session_id)


FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|MERGE|COPY|CALL|DO|VACUUM|REINDEX|SET|LOCK)\b",
    re.IGNORECASE,
)


class SQLDraft(BaseModel):
    curated_ques: str = Field(description="The user's question rewritten as one clear, unambiguous analytics question, keeping the user's intent exactly")
    sql: str = Field(description="One PostgreSQL query answering the question. Plain SQL, no markdown")


# ------------------------------------------------------------------ AI AGENT CODE --------------------------------------------------------------------------------

def prompt_query_context(state: AgentSchema) -> dict:
    """No LLM call: the real schema + sample rows (cached after the first question) is the context."""

    return {"prompt_query_context": get_db().schema_details("public")}


def generate_sql(state: AgentSchema, config: RunnableConfig = None) -> dict:
    """One LLM call that both clarifies the question and writes the SQL."""

    api_key, session_id = _run_settings(config)

    # Retry after a failed run: show the model its previous SQL and the database error so it can fix it
    fix_section = ""
    if state.sql_query_execution_result.startswith("ERROR"):
        fix_section = (
            "\n\nYOUR PREVIOUS SQL FAILED. Fix it.\n"
            f"Previous SQL:\n{state.generated_sql_query}\n"
            f"Database error:\n{state.sql_query_execution_result}"
        )

    prompt = (
        "You are a senior data analyst at a ride-hailing company. Using the PostgreSQL database below, "
        "first restate the user's question as a clear analytics question (keep their intent exactly; make implicit "
        "filters and metrics explicit; do not invent requirements), then write ONE query that answers it.\n\n"
        "SQL rules:\n"
        "- A single SELECT (CTEs with WITH allowed). Never modify data.\n"
        "- Use schema-qualified tables (public.<table>) and only columns that exist in the schema.\n"
        "- Use the exact category values shown in the sample data (e.g. status, payment_status, user_type).\n"
        "- Alias aggregated columns clearly. Add LIMIT 50 unless the result is naturally small.\n"
        "- If the user asks to change data, still write the SQL they asked for; a separate safety check will block it.\n\n"
        f"DATABASE SCHEMA:\n{state.prompt_query_context}\n\n"
        f"USER QUESTION: {state.user_question}"
        f"{fix_section}"
    )

    # The main SQL model first; if it fails (quota, outage), the provider's fallback model.
    draft, last_error = None, None
    for job in ("sql", "sql_fallback"):
        try:
            llm = get_llm(job, state.provider, api_key)
            draft, _ = llm.structured(prompt, SQLDraft)
            _log(llm, job, api_key, session_id)
            break
        except LLMError as e:
            last_error = e
    if draft is None:
        raise last_error

    query =re.sub(r"^```(?:sql)?\s*|\s*```$", "", draft.sql.strip(), flags=re.IGNORECASE).strip()
    return {
        "curated_ques": draft.curated_ques.strip(),
        "generated_sql_query": query,
        "sql_attempts": state.sql_attempts + 1,
    }


def check_safety(state: AgentSchema) -> dict:

    query = state.generated_sql_query.strip().rstrip(";").strip()

    is_safe = (
        bool(query)
        and query.lower().startswith(("select", "with"))
        and ";" not in query  # single statement only
        and not FORBIDDEN_KEYWORDS.search(query)
    )

    return {"is_safe": "Yes" if is_safe else "No"}


def execute_sql(state: AgentSchema) -> dict:

    result = get_db().execute_sql(state.generated_sql_query)
    return {"sql_query_execution_result": result}


def answer_prompt(question: str, sql_query: str, result: str) -> str:
    return (
        "You are a data analyst. Answer the question in clear, plain English using ONLY the query result below. "
        "Quote the key numbers, rounded sensibly (2 decimals for money and averages, thousands separators for counts). "
        "If the result starts with 'ERROR', explain briefly that the query failed and why. "
        "If the result was truncated, say so.\n\n"
        f"QUESTION: {question}\n\n"
        f"SQL:\n{sql_query}\n\n"
        f"RESULT:\n{result}"
    )


def final_answer(state: AgentSchema, config: RunnableConfig = None) -> dict:

    api_key, session_id = _run_settings(config)
    llm = get_llm("answer", state.provider, api_key)
    prompt = answer_prompt(state.curated_ques or state.user_question, state.generated_sql_query, state.sql_query_execution_result)
    answer = llm.text(prompt).text
    _log(llm, "answer", api_key, session_id)
    return {"final_answer": answer}


def stream_final_answer(state: dict, api_key: str | None = None, session_id: str | None = None):
    """Yield the answer piece by piece (used by the Streamlit UI)."""

    llm = get_llm("answer", state.get("provider", "gemini"), api_key)
    prompt = answer_prompt(
        state.get("curated_ques") or state.get("user_question", ""),
        state.get("generated_sql_query", ""),
        state.get("sql_query_execution_result", ""),
    )
    yield from llm.stream(prompt)
    _log(llm, "answer", api_key, session_id)


REFUSAL = (
    "I can only run read-only (SELECT) queries, so I didn't execute this one. "
    "Try asking a question about the data instead of asking to change it."
)


def refuse(state: AgentSchema) -> dict:

    return {"final_answer": REFUSAL}

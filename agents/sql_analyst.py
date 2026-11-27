import os
import re
import sys
from functools import lru_cache

from pydantic import BaseModel, Field

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from utils.config import DB_CONFIG
from utils.database import DatabaseUtil
from utils.llm_pick import pick_llm
from models.schema import AgentSchema


@lru_cache(maxsize=1)
def get_db() -> DatabaseUtil:
    return DatabaseUtil(DB_CONFIG)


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


def generate_sql(state: AgentSchema) -> dict:
    """One LLM call that both clarifies the question and writes the SQL."""

    # lite model first: fast, scored 10/10 on tests/eval_agent.py, and has more free quota.
    # If it fails (e.g. per-minute limit), fall back to the medium model.
    llm = pick_llm("lower").with_structured_output(SQLDraft).with_fallbacks(
        [pick_llm("medium").with_structured_output(SQLDraft)]
    )

    # Retry after a failed run: show the model its previous SQL and the database error so it can fix it
    fix_section = ""
    if state.sql_query_execution_result.startswith("ERROR"):
        fix_section = (
            "\n\nYOUR PREVIOUS SQL FAILED. Fix it.\n"
            f"Previous SQL:\n{state.generated_sql_query}\n"
            f"Database error:\n{state.sql_query_execution_result}"
        )

    draft = llm.invoke(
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

    query = re.sub(r"^```(?:sql)?\s*|\s*```$", "", draft.sql.strip(), flags=re.IGNORECASE).strip()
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


def final_answer(state: AgentSchema) -> dict:

    prompt = answer_prompt(state.curated_ques or state.user_question, state.generated_sql_query, state.sql_query_execution_result)
    return {"final_answer": pick_llm("lower").invoke(prompt).text.strip()}


def stream_final_answer(state: dict):
    """Yield the answer token by token (used by the Streamlit UI)."""

    prompt = answer_prompt(
        state.get("curated_ques") or state.get("user_question", ""),
        state.get("generated_sql_query", ""),
        state.get("sql_query_execution_result", ""),
    )
    for chunk in pick_llm("lower").stream(prompt):
        if chunk.text:
            yield chunk.text


REFUSAL = (
    "I can only run read-only (SELECT) queries, so I didn't execute this one. "
    "Try asking a question about the data instead of asking to change it."
)


def refuse(state: AgentSchema) -> dict:

    return {"final_answer": REFUSAL}

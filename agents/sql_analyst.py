import os
import re
import sys
from collections.abc import Iterator
from functools import lru_cache
from typing import Literal

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from utils.config import DB_CONFIG
from utils.database import DEMO_DESCRIPTION, DatabaseUtil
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


def _source(config: RunnableConfig | None):
    """The data the question is about: the visitor's uploaded files if any, else the demo database.
    Like the key, it travels in the run config and is never put in the graph state."""
    return (config or {}).get("configurable", {}).get("datasource") or get_db()


def _log(llm: LLM, job: str, api_key: str | None, session_id: str | None) -> None:
    record_usage(provider=llm.provider, model=llm.model, job=job, own_key=bool(api_key),
                 usage=llm.last_usage, session_id=session_id)


FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|MERGE|COPY|CALL|DO|VACUUM|REINDEX|SET|LOCK"
    r"|ATTACH|DETACH|INSTALL|LOAD|PRAGMA|EXPORT|IMPORT|CHECKPOINT)\b",
    re.IGNORECASE,
)


class SQLDraft(BaseModel):
    # Deciding the kind of message in the same call as the SQL keeps it to two AI calls per question
    # (a separate router call pushed the free Gemini key over its per-minute limit).
    intent: Literal["data", "report", "chat"] = Field(
        description="data = needs facts or numbers from the database (including follow-ups and 'a report on <topic>'); "
                    "report = asks to summarize or write a report of THIS conversation / what was found so far; "
                    "chat = greetings, thanks, or questions about the assistant itself"
    )
    curated_ques: str = Field(description="The user's message rewritten as one clear, self-contained request, keeping the user's intent exactly")
    chart_hint: Literal["none", "bar", "line", "stat"] = Field(
        "none", description="For intent 'data', the chart that best fits the question: line = a trend over time, "
                            "bar = compare categories, stat = one headline number, none = a list or detail table")
    sql: str = Field(description="For intent 'data': one SQL query (in the database's dialect) answering the question, plain SQL, no markdown. Otherwise an empty string")


# ------------------------------------------------------------------ AI AGENT CODE --------------------------------------------------------------------------------

DATA_DESCRIPTION = DEMO_DESCRIPTION


def prompt_query_context(state: AgentSchema, config: RunnableConfig = None) -> dict:
    """No LLM call: the real schema + sample rows (cached after the first question) is the context."""

    return {"prompt_query_context": _source(config).prompt_context()}


def generate_sql(state: AgentSchema, config: RunnableConfig = None) -> dict:
    """One LLM call that both clarifies the question and writes the SQL."""

    api_key, session_id = _run_settings(config)
    source = _source(config)

    # Retry after a failed run: show the model its previous SQL and the database error so it can fix it
    fix_section = ""
    if state.sql_query_execution_result.startswith("ERROR"):
        fix_section = (
            "\n\nYOUR PREVIOUS SQL FAILED. Fix it.\n"
            f"Previous SQL:\n{state.generated_sql_query}\n"
            f"Database error:\n{state.sql_query_execution_result}"
        )

    # Earlier turns, so follow-ups ("and by city?") can be understood. The restated question must stand alone.
    history_section = ""
    if state.history.strip():
        history_section = (
            "CONVERSATION SO FAR (use it to understand follow-ups such as 'and by city?' or 'what about last month?'; "
            "your restated question must make sense on its own):\n"
            f"{state.history}\n\n"
        )

    can_report = bool(state.history.strip())
    prompt = (
        f"You are a senior data analyst. The data is {source.description}.\n\n"
        "First decide what the user's message is:\n"
        "- data: they want facts or numbers from the database, including follow-ups such as 'and by city?' and "
        "requests like 'give me a report on revenue' about a topic. When unsure, choose data.\n"
        + ("- report: they want a summary, recap or report of THIS conversation or of what was found so far.\n"
           if can_report else "- (report is not possible yet: there is no conversation so far.)\n")
        + "- chat: greetings, thanks, or questions about you (what you can do, how you work).\n"
        "For report and chat, restate the message and leave sql empty.\n\n"
        f"For data: using the {source.dialect} database below, restate the user's question as a clear analytics question "
        "(keep their intent exactly; make implicit filters and metrics explicit; do not invent requirements), "
        "then write ONE query that answers it.\n\n"
        "SQL rules:\n"
        "- A single SELECT (CTEs with WITH allowed). Never modify data.\n"
        f"- Write {source.dialect} SQL. Use only tables and columns that exist in the schema.\n"
        f"{source.sql_rules}"
        "- Alias aggregated columns clearly. Add LIMIT 50 unless the result is naturally small.\n"
        "- If the user asks to change data, still write the SQL they asked for; a separate safety check will block it.\n\n"
        f"DATABASE SCHEMA:\n{state.prompt_query_context}\n\n"
        f"{history_section}"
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

    # Keep the decision consistent with what we can actually do.
    intent = draft.intent
    if fix_section:
        intent = "data"  # a retry of a failed query is always a data question
    elif intent == "data" and not query:
        intent = "chat"  # no query to run: reply in words instead of "query blocked"
    elif intent == "report" and not can_report:
        intent = "data" if query else "chat"
    if intent != "data":
        query = ""
    return {
        "intent": intent,
        "chart_hint": draft.chart_hint if intent == "data" else "none",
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


def execute_sql(state: AgentSchema, config: RunnableConfig = None) -> dict:

    result = _source(config).execute_sql(state.generated_sql_query)
    return {"sql_query_execution_result": result}


NUMBER_RULES = (
    "Numbers: thousands separators for counts (61,073), 2 decimals for money and averages, "
    "percentages with 1 decimal. Round each number once and use that same value everywhere (headline, table, "
    "bullets). Never add a currency symbol ($, ₹, €, £) unless a column name or the values themselves show one: "
    "write 396,243.00, not $396,243.00."
)


def answer_prompt(question: str, sql_query: str, result: str) -> str:
    """Analyst-style answer: direct answer, breakdown, insights, meaning, caveats, follow-ups."""
    return (
        "You are a senior data analyst explaining a result to a business user. Use ONLY the query result below. "
        "Never invent or estimate numbers that aren't in it; any percentage or difference you mention must be "
        "computed from the numbers shown.\n\n"
        "Write Markdown in this order. Match the depth to the question: a single-number answer gets short sections, "
        "a breakdown gets the full treatment.\n"
        "1. The direct answer as the first line, in **bold**, with the key number(s).\n"
        "2. A Markdown table of the breakdown (at most 15 rows; say how many more exist). Skip it for a single value.\n"
        "3. `### Key insights`: 2-4 bullets (largest and smallest, share of the total, gaps, patterns).\n"
        "4. `### What it means`: 1-2 sentences on the business meaning.\n"
        "5. `### Caveats`: how you read the question, filters the SQL applied, rows cut off by the 50-row limit, "
        "missing values. Keep it short and honest.\n"
        "6. `### You could also ask`: 2-3 short follow-up questions this database can answer.\n\n"
        "If the result starts with 'ERROR', skip the structure: say the query failed, the likely reason in plain words, "
        "and how to rephrase. If the result has no rows, say so and suggest why.\n"
        f"{NUMBER_RULES}\n\n"
        f"QUESTION: {question}\n\n"
        f"SQL:\n{sql_query}\n\n"
        f"RESULT:\n{result}"
    )


def report_prompt(request: str, transcript: str, kind: Literal["report", "summary"] = "report",
                  description: str = DATA_DESCRIPTION) -> str:
    """A detailed summary or report of the conversation so far, from facts already in it."""
    return (
        f"You are a senior data analyst. Write a detailed {kind} of the conversation below, in which a user explored "
        f"{description} with a data assistant. Use ONLY facts and numbers that appear in the conversation; "
        "don't invent new ones. If something wasn't covered, say so rather than guessing.\n\n"
        "Markdown structure:\n"
        "# A short title\n"
        "**Overview:** 2-3 sentences on what was explored.\n"
        "## Key findings: numbered, most important first, each with its numbers.\n"
        "## Details: one short subsection per topic, with a small table where it helps.\n"
        "## What it means: the business takeaways.\n"
        "## Caveats and open questions\n"
        "## Suggested next questions: 3 questions worth asking next.\n"
        f"{NUMBER_RULES}\n\n"
        f"USER'S REQUEST: {request}\n\n"
        f"CONVERSATION:\n{transcript}"
    )


def chat_prompt(message: str, history: str, description: str = DATA_DESCRIPTION) -> str:
    """Small talk: a short, friendly reply that steers back to the data."""
    return (
        f"You are a friendly data assistant for {description}. You answer questions by writing and running "
        "read-only SQL, and you can write a detailed summary or report of the conversation on request. "
        "Reply briefly (2-4 sentences) to the message below. Don't state any numbers about the data: "
        "you haven't queried it in this reply. Where it fits, suggest 2 example questions.\n\n"
        f"CONVERSATION SO FAR:\n{history or '(none)'}\n\n"
        f"MESSAGE: {message}"
    )


def final_answer(state: AgentSchema, config: RunnableConfig = None) -> dict:

    api_key, session_id = _run_settings(config)
    llm = get_llm("answer", state.provider, api_key)
    prompt = answer_prompt(state.curated_ques or state.user_question, state.generated_sql_query, state.sql_query_execution_result)
    answer = llm.text(prompt).text
    _log(llm, "answer", api_key, session_id)
    return {"final_answer": answer}


def write_report(state: AgentSchema, config: RunnableConfig = None) -> dict:
    api_key, session_id = _run_settings(config)
    llm = get_llm("answer", state.provider, api_key)
    answer = llm.text(report_prompt(state.user_question, state.history, description=_source(config).description)).text
    _log(llm, "report", api_key, session_id)
    return {"final_answer": answer}


def chat_reply(state: AgentSchema, config: RunnableConfig = None) -> dict:
    api_key, session_id = _run_settings(config)
    llm = get_llm("answer", state.provider, api_key)
    answer = llm.text(chat_prompt(state.user_question, state.history, _source(config).description)).text
    _log(llm, "chat", api_key, session_id)
    return {"final_answer": answer}


# ---- streaming versions, used by the Streamlit UI -------------------------------------------

def _stream(provider: str, prompt: str, log_job: str, api_key: str | None, session_id: str | None) -> Iterator[str]:
    llm = get_llm("answer", provider, api_key)
    yield from llm.stream(prompt)
    _log(llm, log_job, api_key, session_id)


def stream_final_answer(state: dict, api_key: str | None = None, session_id: str | None = None) -> Iterator[str]:
    """Yield the analyst answer piece by piece."""
    prompt = answer_prompt(
        state.get("curated_ques") or state.get("user_question", ""),
        state.get("generated_sql_query", ""),
        state.get("sql_query_execution_result", ""),
    )
    yield from _stream(state.get("provider", "gemini"), prompt, "answer", api_key, session_id)


def stream_report(provider: str, request: str, transcript: str, kind: Literal["report", "summary"] = "report",
                  api_key: str | None = None, session_id: str | None = None,
                  description: str = DATA_DESCRIPTION) -> Iterator[str]:
    yield from _stream(provider, report_prompt(request, transcript, kind, description), kind, api_key, session_id)


def stream_chat_reply(provider: str, message: str, history: str, api_key: str | None = None,
                      session_id: str | None = None, description: str = DATA_DESCRIPTION) -> Iterator[str]:
    yield from _stream(provider, chat_prompt(message, history, description), "chat", api_key, session_id)


REFUSAL = (
    "I can only run read-only (SELECT) queries, so I didn't execute this one. "
    "Try asking a question about the data instead of asking to change it."
)


def refuse(state: AgentSchema) -> dict:

    return {"final_answer": REFUSAL}

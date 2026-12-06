import logging
import uuid

import streamlit as st

from agents.graph import app_without_answer as agent
from agents.sql_analyst import stream_final_answer
from utils.config import FREE_DAILY_LIMIT, MAX_QUESTIONS_PER_SESSION
from utils.llm_pick import CLAUDE_TIERS, DEFAULT_CLAUDE_TIER, MODELS, PROVIDER_NAMES, PROVIDERS
from utils.providers import LLMError
from utils.usage import free_questions_used_today, try_use_free_question

st.set_page_config(page_title="AI Data Agent", page_icon=":material/local_taxi:")

STEP_LABELS = {
    "prompt_query_context": "Reading the database schema",
    "generate_sql": "Understanding the question and writing SQL",
    "check_safety": "Checking query safety",
    "execute_sql": "Running the query",
    "refuse": "Query blocked",
}

SUGGESTIONS = {
    ":material/payments: Revenue by payment method": "What is the total revenue by payment method?",
    ":material/star: Top rated drivers": "Who are the top 5 drivers by average rating with at least 20 ratings?",
    ":material/cancel: Cancellation reasons": "Break down cancelled rides by cancellation reason",
    ":material/trending_up: Monthly ride trend": "How many completed rides were there each month?",
}

KEY_HELP = {
    "gemini": "Optional. Without a key you use the free demo, which has a daily limit.",
    "claude": "Get one at platform.claude.com (API keys page).",
    "openai": "Get one at platform.openai.com (API keys page).",
}


@st.cache_data(ttl=60, show_spinner=False)
def cached_free_used() -> int:
    return free_questions_used_today()


def render_details(details: dict) -> None:
    if details.get("provider"):
        model = MODELS.get(details["provider"], {}).get("sql", "")
        st.caption(f"Answered with {PROVIDER_NAMES.get(details['provider'], details['provider'])} ({model})")
    if details.get("curated_ques"):
        st.markdown(f"**Curated question:** {details['curated_ques']}")
    if details.get("generated_sql_query"):
        st.code(details["generated_sql_query"], language="sql")
    if details.get("sql_query_execution_result"):
        st.text(details["sql_query_execution_result"])


def forget_key(provider: str) -> None:
    st.session_state[f"api_key_{provider}"] = ""


if "messages" not in st.session_state:
    st.session_state.messages = []
if "session_id" not in st.session_state:
    st.session_state.session_id = uuid.uuid4().hex

# ---------------------------------------------------------------- sidebar: model + key
with st.sidebar:
    st.header("Settings")
    provider = st.segmented_control(
        "AI model", options=list(PROVIDERS), format_func=PROVIDERS.get, default="gemini", required=True, key="provider"
    )
    # Which model actually runs. For Claude, the visitor also picks a level (Fable, Opus, Sonnet, Haiku).
    model_choice = provider
    if provider == "claude":
        model_choice = st.selectbox(
            "Claude model",
            options=list(CLAUDE_TIERS),
            format_func=CLAUDE_TIERS.get,
            index=list(CLAUDE_TIERS).index(DEFAULT_CLAUDE_TIER),
            key="claude_tier",
            help="More accurate models cost more per question on your key. Opus is the best balance.",
        )
    api_key = st.text_input(
        f"Your {PROVIDERS[provider].replace(' (free)', '')} API key",
        type="password",
        key=f"api_key_{provider}",
        help=KEY_HELP[provider],
        placeholder="Optional" if provider == "gemini" else "Required for this model",
    ).strip()
    if api_key:
        st.button("Forget my key", icon=":material/key_off:", on_click=forget_key, args=(provider,), width="stretch")
        st.caption(":material/lock: Using your own key. It stays in this browser tab only and is never saved or logged.")
    elif provider == "gemini":
        free_status = st.empty()  # filled at the end of the run, after this question is counted
    else:
        st.caption(":material/info: Paste your key to use this model. It stays in this browser tab only.")

using_free_demo = provider == "gemini" and not api_key

# ---------------------------------------------------------------- chat
st.title(":material/local_taxi: AI Data Agent")
st.caption("Ask questions about riders, drivers, rides, payments and ratings. The agent writes and runs read-only SQL for you.")

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        if msg.get("details"):
            with st.expander("How I got this", type="compact"):
                render_details(msg["details"])
        st.markdown(msg["content"])

questions_asked = sum(1 for m in st.session_state.messages if m["role"] == "user")
limit_reached = using_free_demo and questions_asked >= MAX_QUESTIONS_PER_SESSION

if limit_reached:
    st.info(
        f"The free demo allows {MAX_QUESTIONS_PER_SESSION} questions per visit. "
        "Add your own API key in the sidebar to keep going.",
        title="Question limit reached",
    )

prompt = st.chat_input("Ask a question about the ride data", submit_mode="disable", disabled=limit_reached)

if not st.session_state.messages and not limit_reached:
    suggestions = st.empty()
    selected = suggestions.pills("Try asking:", list(SUGGESTIONS), label_visibility="collapsed")
    if selected:
        prompt = SUGGESTIONS[selected]
    if prompt:
        suggestions.empty()


def blocked_reason() -> str | None:
    """Why this question can't run right now, or None if it can."""
    if provider != "gemini" and not api_key:
        return f"To use {PROVIDERS[provider]}, paste your API key in the sidebar, or switch to Gemini (free)."
    if using_free_demo:
        allowed, _ = try_use_free_question()
        cached_free_used.clear()
        if not allowed:
            return (f"The free demo has used all {FREE_DAILY_LIMIT} questions for today. "
                    "Add your own API key in the sidebar, or come back tomorrow.")
    return None


if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        state: dict = {"provider": model_choice}
        reason = blocked_reason()
        if reason:
            answer = reason
            st.warning(answer)
        else:
            run_config = {"configurable": {"api_key": api_key or None, "session_id": st.session_state.session_id}}
            try:
                with st.status(":shimmer[Thinking]", type="compact") as status:
                    updates = agent.stream({"user_question": prompt, "provider": model_choice}, config=run_config, stream_mode="updates")
                    for update in updates:
                        for node, changes in update.items():
                            changes = changes or {}
                            state.update(changes)
                            with st.status(STEP_LABELS.get(node, node), type="step", state="complete"):
                                if node == "generate_sql":
                                    st.write(changes.get("curated_ques", ""))
                                    st.code(changes.get("generated_sql_query", ""), language="sql")
                                elif node == "check_safety":
                                    st.write("Safe to run" if changes.get("is_safe") == "Yes" else "Not a read-only query")
                                elif node == "execute_sql":
                                    st.text(changes.get("sql_query_execution_result", ""))
                    status.update(label="How I got this", state="complete")

                if state.get("final_answer"):  # refused: fixed message, no AI call
                    answer = state["final_answer"]
                    st.markdown(answer)
                else:
                    answer = st.write_stream(stream_final_answer(state, api_key or None, st.session_state.session_id))
                    state["final_answer"] = answer
            except LLMError as e:  # quota, bad key, refusal: a message that's safe to show
                answer = str(e)
                st.error(answer)
            except Exception:
                logging.exception("Answering failed")  # server log only; the user sees a plain message
                answer = "Something went wrong while answering. Please try again."
                st.error(answer)

    st.session_state.messages.append({"role": "assistant", "content": answer, "details": state})

if using_free_demo:
    left = max(FREE_DAILY_LIMIT - cached_free_used(), 0)
    free_status.caption(f":material/redeem: Free demo: **{left}** of {FREE_DAILY_LIMIT} questions left today (shared by all visitors).")

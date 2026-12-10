import logging
import uuid

import streamlit as st

from agents.graph import app_without_answer as agent
from agents.sql_analyst import check_safety, get_db, stream_chat_reply, stream_final_answer, stream_report
from models.schema import AgentSchema
from ui.charts import result_view
from ui.data_panel import DATA_CHOICES, render_quality, uploaded_data
from ui.designer_panel import render_designer
from utils import conversations as store
from utils.chat_memory import ANSWER_KINDS, build_history, build_transcript, count_answers
from utils.config import FREE_DAILY_LIMIT, FREE_QUESTIONS_PER_CHAT
from utils.database import DEMO_DESCRIPTION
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
INTENT_LABELS = {
    "data": "A question about the data",
    "report": "A request for a summary or report of this chat",
    "chat": "A chat message, no data needed",
}

SUGGESTIONS = {
    ":material/payments: Revenue by payment method": "What is the total revenue by payment method?",
    ":material/star: Top rated drivers": "Who are the top 5 drivers by average rating with at least 20 ratings?",
    ":material/cancel: Cancellation reasons": "Break down cancelled rides by cancellation reason",
    ":material/trending_up: Monthly ride trend": "How many completed rides were there each month?",
}

MODES = {"ask": ":material/forum: Ask questions", "design": ":material/schema: Design a schema"}

FILE_SUGGESTIONS = {
    ":material/description: Describe my data": "Describe each table: what it seems to contain, its columns and how many rows it has.",
    ":material/table_rows: First 10 rows": "Show the first 10 rows.",
    ":material/leaderboard: Biggest categories": "For the main text column, which values appear most often?",
    ":material/functions: Key numbers": "Give me the count, sum, average, minimum and maximum of each numeric column.",
}

KEY_HELP = {
    "gemini": "Optional. Without a key you use the free demo, which has daily and per-chat limits.",
    "claude": "Get one at platform.claude.com (API keys page).",
    "openai": "Get one at platform.openai.com (API keys page).",
}



# ---------------------------------------------------------------- helpers

@st.cache_data(ttl=60, show_spinner=False)
def cached_free_used() -> int:
    return free_questions_used_today()


def sign_in_available() -> bool:
    """Google sign-in works only when [auth] is set in .streamlit/secrets.toml (or Streamlit Cloud secrets)."""
    try:
        return bool(st.secrets["auth"].get("client_id") and st.secrets["auth"].get("client_secret"))
    except Exception:  # no secrets file, or no [auth] section yet
        return False


def render_details(details: dict) -> None:
    if details.get("data_source", "demo") != "demo":
        st.caption(f"Data: {details['data_source']}")
    if details.get("provider"):
        model = MODELS.get(details["provider"], {}).get("sql", "")
        st.caption(f"Answered with {PROVIDER_NAMES.get(details['provider'], details['provider'])} ({model})")
    if details.get("curated_ques"):
        st.markdown(f"**Curated question:** {details['curated_ques']}")
    if details.get("generated_sql_query"):
        st.code(details["generated_sql_query"], language="sql")
    if details.get("sql_query_execution_result"):
        st.text(details["sql_query_execution_result"])


def fetch_result(sql: str, source) -> "pd.DataFrame | None":
    """The full result (up to 10,000 rows) for the chart and CSV. Safety-checked again; None on any problem."""
    if not sql or check_safety(AgentSchema(user_question="", generated_sql_query=sql))["is_safe"] != "Yes":
        return None
    try:
        return (source or get_db()).fetch_frame(sql)
    except Exception:
        logging.exception("Fetching the full result failed")
        return None


def load_frame(index: int) -> None:
    """For a saved chat on the demo data: run its SQL again to bring back the chart and CSV."""
    msg = ss.messages[index]
    msg["frame"] = fetch_result((msg.get("details") or {}).get("generated_sql_query", ""), None)


def download_button(content: str, key: str) -> None:
    st.download_button("Download as Markdown", data=content, file_name="ai-data-agent-report.md",
                       mime="text/markdown", icon=":material/download:", key=key)


# ---------------------------------------------------------------- session + account

ss = st.session_state
for name, default in {
    "messages": [], "session_id": uuid.uuid4().hex, "conv_id": None, "chat_closed": False,
    "carried_summary": "", "closing_summary": "", "user_id": None, "auto_summary": True,
}.items():
    ss.setdefault(name, default)

SIGN_IN = sign_in_available()
signed_in = SIGN_IN and st.user.is_logged_in
if signed_in and ss.user_id is None:
    ss.user_id = store.upsert_user(st.user.email, getattr(st.user, "name", None))
    if ss.user_id:
        ss.auto_summary = store.get_settings(ss.user_id).get("auto_summary", True)
can_save = bool(signed_in and ss.user_id)


def start_new_chat(carry: str = "") -> None:
    ss.messages, ss.conv_id, ss.chat_closed = [], None, False
    ss.carried_summary, ss.closing_summary = carry, ""


def open_chat(conv_id: str) -> None:
    conv = store.load_conversation(conv_id, ss.user_id)
    if conv:
        ss.messages, ss.conv_id, ss.chat_closed = conv["messages"], conv_id, conv["closed"]
        ss.carried_summary, ss.closing_summary = conv["carried_summary"] or "", conv["summary"] or ""


def delete_chat(conv_id: str) -> None:
    store.delete_conversation(conv_id, ss.user_id)
    if ss.conv_id == conv_id:
        start_new_chat()


def save_settings() -> None:
    if can_save:
        store.save_settings(ss.user_id, {"auto_summary": ss.auto_summary})


def remember(message: dict) -> None:
    """Add a message to this chat, and save it for signed-in users."""
    ss.messages.append(message)
    if not can_save:
        return
    if ss.conv_id is None:
        first_question = next((m["content"] for m in ss.messages if m["role"] == "user"), "New chat")
        ss.conv_id = store.create_conversation(ss.user_id, store.make_title(first_question), ss.carried_summary)
    if ss.conv_id:
        store.add_message(ss.conv_id, ss.user_id, message["role"], message["content"],
                          message.get("kind", "answer"), message.get("details"))


# ---------------------------------------------------------------- sidebar

with st.sidebar:
    if signed_in:
        st.caption(f":material/account_circle: Signed in as **{getattr(st.user, 'name', None) or st.user.email}**")
        if st.button("Sign out", icon=":material/logout:", width="stretch"):
            st.logout()
    elif SIGN_IN:
        if st.button("Sign in with Google", icon=":material/login:", width="stretch"):
            st.login()
        st.caption("Sign in to save your chats. You can also just start asking as a guest.")

    st.button("New chat", icon=":material/add_comment:", on_click=start_new_chat, width="stretch")

    if can_save:
        chats = store.list_conversations(ss.user_id)
        if chats:
            st.subheader("Your chats")
            for chat in chats:
                left, right = st.columns([5, 1], vertical_alignment="center")
                left.button(chat["title"], key=f"open_{chat['id']}", on_click=open_chat, args=(chat["id"],),
                            type="primary" if chat["id"] == ss.conv_id else "tertiary", width="stretch",
                            icon=":material/lock:" if chat["closed"] else None)
                right.button(":material/delete:", key=f"del_{chat['id']}", on_click=delete_chat,
                             args=(chat["id"],), type="tertiary", help="Delete this chat")
    elif not SIGN_IN:
        st.caption(":material/info: Chats aren't saved in this version of the app.")

    st.divider()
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
        st.button("Forget my key", icon=":material/key_off:", on_click=lambda: ss.update({f"api_key_{provider}": ""}),
                  width="stretch")
        st.caption(":material/lock: Using your own key. It stays in this browser tab only and is never saved or logged.")
    elif provider == "gemini":
        free_status = st.empty()  # filled at the end of the run, after this question is counted
    else:
        st.caption(":material/info: Paste your key to use this model. It stays in this browser tab only.")

    st.toggle(
        f"Auto-summary at {FREE_QUESTIONS_PER_CHAT} questions", key="auto_summary", on_change=save_settings,
        help=f"On the free demo a chat holds {FREE_QUESTIONS_PER_CHAT} questions. With this on, the last answer "
             "is followed by a detailed summary of the chat, which carries over to your next chat.",
    )

using_free_demo = provider == "gemini" and not api_key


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


def show_free_status(chat_left: int | None = None) -> None:
    """The sidebar line with what's left of the free demo (filled last, after this run's use is counted)."""
    if not using_free_demo:
        return
    left = max(FREE_DAILY_LIMIT - cached_free_used(), 0)
    chat = (f"**{chat_left}** of {FREE_QUESTIONS_PER_CHAT} questions left in this chat · " if chat_left is not None else "")
    free_status.caption(f":material/redeem: Free demo: {chat}**{left}** of {FREE_DAILY_LIMIT} left today for all visitors.")


# ---------------------------------------------------------------- page

st.title(":material/local_taxi: AI Data Agent")
mode = st.segmented_control(
    "Mode", options=list(MODES), format_func=MODES.get, default="ask", required=True, key="mode",
    label_visibility="collapsed",
)

if mode == "design":  # Schema Designer: needs uploaded files
    designer_data = uploaded_data(on_change=start_new_chat)
    if designer_data:
        render_quality(designer_data)
    render_designer(designer_data, model_choice, api_key or None, ss.session_id, blocked_reason)
    show_free_status()
    st.stop()

# ---------------------------------------------------------------- chat

data_choice = st.segmented_control(
    "Data", options=list(DATA_CHOICES), format_func=DATA_CHOICES.get, default="demo", required=True,
    key="data_choice", on_change=start_new_chat, label_visibility="collapsed",
)
datasource = None  # None = the demo database
if data_choice == "files":
    datasource = uploaded_data(on_change=start_new_chat)
    if datasource:
        render_quality(datasource)
else:
    st.caption("Ask questions about riders, drivers, rides, payments and ratings. The agent writes and runs "
               "read-only SQL for you. Ask for a summary or report of the chat at any time.")
waiting_for_files = data_choice == "files" and datasource is None
source_description = datasource.description if datasource else DEMO_DESCRIPTION
source_label = "demo" if datasource is None else "your files: " + ", ".join(datasource.file_names)

if ss.carried_summary and not ss.messages:
    with st.expander("Continuing from your previous chat. I remember its summary.", icon=":material/history:"):
        st.markdown(ss.carried_summary)

for i, msg in enumerate(ss.messages):
    with st.chat_message(msg["role"]):
        details = msg.get("details") or {}
        if details.get("generated_sql_query") or details.get("provider"):
            with st.expander("How I got this", type="compact"):
                render_details(details)
        st.markdown(msg["content"])
        if msg.get("kind") in ("report", "summary"):
            download_button(msg["content"], key=f"dl_{i}")
        elif msg.get("frame") is not None:
            result_view(msg["frame"], details.get("chart_hint", "none"), key=f"m{i}")
        elif (msg["role"] == "assistant" and details.get("generated_sql_query") and details.get("data_source") == "demo"
              and not details.get("sql_query_execution_result", "").startswith("ERROR")):
            st.button("Show chart and data", icon=":material/bar_chart:", key=f"load_{i}", type="tertiary",
                      on_click=load_frame, args=(i,))

answered = count_answers(ss.messages)
chat_full = ss.chat_closed or (using_free_demo and answered >= FREE_QUESTIONS_PER_CHAT)

if chat_full:
    st.info(
        f"This chat reached the free demo's limit of {FREE_QUESTIONS_PER_CHAT} questions. "
        + ("Continue in a new chat: I'll bring the summary with me. " if ss.closing_summary else "Continue in a new chat. ")
        + "Or add your own API key in the sidebar for unlimited questions.",
        title="Chat complete", icon=":material/task_alt:",
    )
    st.button("Continue in a new chat", icon=":material/arrow_forward:", type="primary",
              on_click=start_new_chat, args=(ss.closing_summary,))

prompt = st.chat_input(
    "Upload a file above to start" if waiting_for_files
    else "Ask a question about your data" if datasource else "Ask a question about the ride data",
    submit_mode="disable", disabled=chat_full or waiting_for_files,
)

if not ss.messages and not chat_full and not waiting_for_files:
    choices = FILE_SUGGESTIONS if datasource else SUGGESTIONS
    suggestions = st.empty()
    selected = suggestions.pills("Try asking:", list(choices), label_visibility="collapsed", key=f"pills_{data_choice}")
    if selected:
        prompt = choices[selected]
    if prompt:
        suggestions.empty()



if prompt and not chat_full and not waiting_for_files:
    history = build_history(ss.messages, ss.carried_summary)
    transcript = build_transcript(ss.messages, ss.carried_summary)
    remember({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    key = api_key or None
    with st.chat_message("assistant"):
        state: dict = {"provider": model_choice, "data_source": source_label}
        frame = None  # the full result, for the chart and CSV (kept in this tab only, never saved)
        kind = "answer"
        reason = blocked_reason()
        if reason:
            answer, kind = reason, "notice"
            st.warning(answer)
        else:
            run_config = {"configurable": {"api_key": key, "session_id": ss.session_id, "datasource": datasource}}
            try:
                with st.status(":shimmer[Thinking]", type="compact") as status:
                    updates = agent.stream({"user_question": prompt, "provider": model_choice, "history": history},
                                           config=run_config, stream_mode="updates")
                    for update in updates:
                        for node, changes in update.items():
                            changes = changes or {}
                            state.update(changes)
                            with st.status(STEP_LABELS.get(node, node), type="step", state="complete"):
                                if node == "generate_sql":
                                    if changes.get("intent", "data") == "data":
                                        st.write(changes.get("curated_ques", ""))
                                        st.code(changes.get("generated_sql_query", ""), language="sql")
                                    else:
                                        st.write(INTENT_LABELS.get(changes.get("intent"), ""))
                                elif node == "check_safety":
                                    st.write("Safe to run" if changes.get("is_safe") == "Yes" else "Not a read-only query")
                                elif node == "execute_sql":
                                    st.text(changes.get("sql_query_execution_result", ""))
                    status.update(label="How I got this", state="complete")

                intent = state.get("intent", "data")
                if intent == "report":
                    kind = "report"
                    answer = st.write_stream(stream_report(model_choice, prompt, transcript, "report", key, ss.session_id,
                                                           description=source_description))
                    download_button(answer, key="dl_new")
                elif intent == "chat":
                    kind = "chat"
                    answer = st.write_stream(stream_chat_reply(model_choice, prompt, history, key, ss.session_id,
                                                               description=source_description))
                elif state.get("final_answer"):  # refused: fixed message, no AI call
                    answer = state["final_answer"]
                    st.markdown(answer)
                else:
                    answer = st.write_stream(stream_final_answer(state, key, ss.session_id))
                    if not state.get("sql_query_execution_result", "").startswith("ERROR"):
                        frame = fetch_result(state.get("generated_sql_query", ""), datasource)
                        if frame is not None:
                            result_view(frame, state.get("chart_hint", "none"), key="new")
                state["final_answer"] = answer
            except LLMError as e:  # quota, bad key, refusal: a message that's safe to show
                answer, kind = str(e), "notice"
                st.error(answer)
            except Exception:
                logging.exception("Answering failed")  # server log only; the user sees a plain message
                answer, kind = "Something went wrong while answering. Please try again.", "notice"
                st.error(answer)

    remember({"role": "assistant", "content": answer, "kind": kind, "details": state, "frame": frame})

    # Free demo: the chat closes after its last question, with a detailed summary if the setting is on.
    answered += kind in ANSWER_KINDS
    if using_free_demo and answered >= FREE_QUESTIONS_PER_CHAT:
        summary = ""
        if ss.auto_summary:
            with st.chat_message("assistant"):
                st.markdown(f"That was question {FREE_QUESTIONS_PER_CHAT} of this chat, so here's a detailed summary "
                            "of everything we found.")
                try:
                    summary = st.write_stream(stream_report(
                        model_choice, "Summarize this whole conversation in detail.",
                        build_transcript(ss.messages, ss.carried_summary), "summary", None, ss.session_id,
                        description=source_description))
                except LLMError as e:
                    st.error(str(e))
            if summary:
                remember({"role": "assistant", "content": summary, "kind": "summary",
                          "details": {"provider": model_choice, "data_source": source_label}})
        ss.chat_closed, ss.closing_summary = True, summary
        if can_save and ss.conv_id:
            store.close_conversation(ss.conv_id, ss.user_id, summary)
        st.rerun()

show_free_status(max(FREE_QUESTIONS_PER_CHAT - answered, 0))

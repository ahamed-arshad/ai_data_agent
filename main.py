import streamlit as st

from agents.graph import app_without_answer as agent
from agents.sql_analyst import stream_final_answer
from utils.config import MAX_QUESTIONS_PER_SESSION

st.set_page_config(page_title="Ola AI data agent", page_icon=":material/local_taxi:")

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


def render_details(details: dict) -> None:
    if details.get("curated_ques"):
        st.markdown(f"**Curated question:** {details['curated_ques']}")
    if details.get("generated_sql_query"):
        st.code(details["generated_sql_query"], language="sql")
    if details.get("sql_query_execution_result"):
        st.text(details["sql_query_execution_result"])


if "messages" not in st.session_state:
    st.session_state.messages = []

st.title(":material/local_taxi: Ola AI data agent")
st.caption("Ask questions about riders, drivers, rides, payments and ratings. The agent writes and runs read-only SQL for you.")

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        if msg.get("details"):
            with st.expander("How I got this", type="compact"):
                render_details(msg["details"])
        st.markdown(msg["content"])

questions_asked = sum(1 for m in st.session_state.messages if m["role"] == "user")
limit_reached = questions_asked >= MAX_QUESTIONS_PER_SESSION

if limit_reached:
    st.info(
        f"This free demo allows {MAX_QUESTIONS_PER_SESSION} questions per visit. "
        "Run it locally from the GitHub repo for unlimited use.",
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

if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        state: dict = {}
        try:
            with st.status(":shimmer[Thinking]", type="compact") as status:
                for update in agent.stream({"user_question": prompt}, stream_mode="updates"):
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

            if state.get("final_answer"):  # refused: fixed message, no LLM call
                answer = state["final_answer"]
                st.markdown(answer)
            else:
                answer = st.write_stream(stream_final_answer(state))
                state["final_answer"] = answer
        except Exception as e:
            answer = f"Something went wrong: {e}"
            st.markdown(answer)

    st.session_state.messages.append({"role": "assistant", "content": answer, "details": state})

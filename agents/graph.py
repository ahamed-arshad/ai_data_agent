import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from langgraph.graph import END, START, StateGraph

from agents.sql_analyst import (
    check_safety,
    execute_sql,
    final_answer,
    generate_sql,
    prompt_query_context,
    refuse,
)
from models.schema import AgentSchema


def route_after_safety(state: AgentSchema) -> str:
    return "execute_sql" if state.is_safe == "Yes" else "refuse"


MAX_SQL_ATTEMPTS = 2  # first try + one retry after a SQL error


def route_after_execute(state: AgentSchema) -> str:
    failed = state.sql_query_execution_result.startswith("ERROR")
    return "retry" if failed and state.sql_attempts < MAX_SQL_ATTEMPTS else "done"


def build_graph(include_answer: bool = True):
    """
    include_answer=False stops after execute_sql so the UI can stream the final answer itself.
    """
    graph = StateGraph(AgentSchema)

    graph.add_node("prompt_query_context", prompt_query_context)
    graph.add_node("generate_sql", generate_sql)
    graph.add_node("check_safety", check_safety)
    graph.add_node("execute_sql", execute_sql)
    graph.add_node("refuse", refuse)

    graph.add_edge(START, "prompt_query_context")
    graph.add_edge("prompt_query_context", "generate_sql")
    graph.add_edge("generate_sql", "check_safety")
    graph.add_conditional_edges(
        "check_safety", route_after_safety, {"execute_sql": "execute_sql", "refuse": "refuse"}
    )
    graph.add_edge("refuse", END)

    # After running: on a SQL error, go back to generate_sql once (it sees the error); otherwise finish
    if include_answer:
        graph.add_node("final_answer", final_answer)
        graph.add_conditional_edges(
            "execute_sql", route_after_execute, {"retry": "generate_sql", "done": "final_answer"}
        )
        graph.add_edge("final_answer", END)
    else:
        graph.add_conditional_edges(
            "execute_sql", route_after_execute, {"retry": "generate_sql", "done": END}
        )

    return graph.compile()


app = build_graph()
app_without_answer = build_graph(include_answer=False)


def run_agent(question: str, provider: str = "gemini", api_key: str | None = None, session_id: str | None = None) -> dict:
    """Run the full agent. The API key goes in the run config, never in the graph state."""
    return app.invoke(
        {"user_question": question, "provider": provider},
        config={"configurable": {"api_key": api_key, "session_id": session_id}},
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Ask the agent one question from the command line.")
    parser.add_argument("question", nargs="*", default=["Top 5 cities by number of completed rides"])
    parser.add_argument("--provider", default="gemini", help="gemini | claude_fable | claude_opus | claude (Sonnet) | claude_haiku | openai")
    args = parser.parse_args()
    result = run_agent(" ".join(args.question), provider=args.provider)
    for key in ("curated_ques", "generated_sql_query", "is_safe", "sql_query_execution_result", "final_answer"):
        print(f"\n=== {key} ===\n{result.get(key)}")

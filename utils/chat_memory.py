"""
Turning a chat into text for the AI.

- build_history():    the last few Q&As, so follow-ups like "and by city?" can be understood
- build_transcript(): the whole chat with each query's result, for summaries and reports

Messages are dicts: {"role": "user" | "assistant", "content": str, "kind": str, "details": dict}.
"notice" messages (limits, errors) are left out. Details never hold an API key.
"""
from __future__ import annotations

ANSWER_KINDS = ("answer", "chat", "report")  # replies that count as one Q&A


def short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def count_answers(messages: list[dict]) -> int:
    return sum(1 for m in messages if m["role"] == "assistant" and m.get("kind", "answer") in ANSWER_KINDS)


def build_history(messages: list[dict], carried: str = "", turns: int = 6) -> str:
    """The last `turns` Q&As (question, SQL, start of the answer), plus the summary carried from an earlier chat."""
    pairs: list[list[str]] = []
    for msg in messages:
        if msg["role"] == "user":
            pairs.append([f"User: {msg['content']}"])
        elif pairs and msg.get("kind", "answer") in ANSWER_KINDS:
            sql = (msg.get("details") or {}).get("generated_sql_query")
            if sql:
                pairs[-1].append(f"SQL used: {sql}")
            pairs[-1].append(f"Assistant: {short(msg['content'], 700)}")
    recent = ["\n".join(pair) for pair in pairs[-turns:]]
    if carried:
        recent.insert(0, f"Summary of the previous chat:\n{short(carried, 3000)}")
    return "\n\n".join(recent)


def build_transcript(messages: list[dict], carried: str = "") -> str:
    """The whole chat, including each query's result (trimmed), for summaries and reports."""
    parts = [f"SUMMARY OF THE PREVIOUS CHAT:\n{carried}"] if carried else []
    for msg in messages:
        if msg["role"] == "user":
            parts.append(f"USER: {msg['content']}")
            continue
        if msg.get("kind") == "notice":
            continue
        details = msg.get("details") or {}
        if details.get("generated_sql_query"):
            parts.append(f"SQL: {details['generated_sql_query']}")
            parts.append(f"QUERY RESULT:\n{short(details.get('sql_query_execution_result', ''), 2000)}")
        parts.append(f"ASSISTANT: {msg['content']}")
    return "\n\n".join(parts)

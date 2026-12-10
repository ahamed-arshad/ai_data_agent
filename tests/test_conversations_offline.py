"""
Offline tests for step 2 (router, memory, analyst answers, chat limits). No AI calls, no database.
The fake model and database come from test_providers_offline.
"""
import pytest

import agents.sql_analyst as sa
from agents.graph import run_agent
from tests.test_providers_offline import FakeLLM, fake  # noqa: F401  (fake is a pytest fixture)
from utils import config, conversations
from utils.chat_memory import build_history, build_transcript, count_answers

HISTORY = "User: How many rides are there?\nSQL used: SELECT COUNT(*) FROM public.rides\nAssistant: **61,073 rides.**"


# --- router -------------------------------------------------------------------------------

def test_small_talk_gets_a_reply_without_any_sql(fake):
    fake["intent"] = "chat"
    state = run_agent("hi, what can you do?")
    assert state["intent"] == "chat"
    assert not state.get("generated_sql_query") and state["final_answer"]
    assert [u["job"] for u in fake["usage"]] == ["sql", "chat"]


def test_report_request_writes_a_report_from_the_conversation(fake):
    fake["intent"] = "report"
    state = run_agent("write a detailed report of what we found", history=HISTORY)
    assert state["intent"] == "report" and not state.get("generated_sql_query")
    assert "61,073 rides" in fake["prompts"][-1]  # the report is written from the conversation
    assert [u["job"] for u in fake["usage"]] == ["sql", "report"]


def test_report_request_with_nothing_to_summarise_gets_a_reply_not_a_report(fake):
    fake["intent"] = "report"
    state = run_agent("summarise our chat")  # no conversation yet
    assert state["intent"] == "chat" and not state.get("generated_sql_query")


def test_report_option_is_only_offered_once_there_is_a_conversation(fake):
    run_agent("summarise our chat")
    assert "report is not possible yet" in fake["prompts"][0]
    run_agent("summarise our chat", history=HISTORY)
    assert "- report: they want a summary" in fake["prompts"][-2]


def test_data_intent_without_sql_is_answered_in_words_not_blocked(fake, monkeypatch):
    original = FakeLLM.structured

    def no_sql(self, prompt, schema):
        draft, usage = original(self, prompt, schema)
        return draft.model_copy(update={"sql": ""}), usage

    monkeypatch.setattr(FakeLLM, "structured", no_sql)
    state = run_agent("how many active vehicles?")
    assert state["intent"] == "chat" and state["final_answer"] != sa.REFUSAL


# --- memory -------------------------------------------------------------------------------

def test_follow_up_sees_the_earlier_conversation(fake):
    run_agent("and how many were completed?", history=HISTORY)
    sql_prompt = next(p for p in fake["prompts"] if "DATABASE SCHEMA" in p)
    assert "CONVERSATION SO FAR" in sql_prompt and "61,073 rides" in sql_prompt


def test_first_question_has_no_history_section(fake):
    run_agent("how many rides?")
    sql_prompt = next(p for p in fake["prompts"] if "DATABASE SCHEMA" in p)
    assert "CONVERSATION SO FAR" not in sql_prompt


MESSAGES = [
    {"role": "user", "content": "How many rides?"},
    {"role": "assistant", "kind": "answer", "content": "**61,073 rides.**",
     "details": {"generated_sql_query": "SELECT COUNT(*) FROM public.rides", "sql_query_execution_result": "count\n61073"}},
    {"role": "user", "content": "hello"},
    {"role": "assistant", "kind": "chat", "content": "Hi! Ask me about rides."},
    {"role": "user", "content": "revenue?"},
    {"role": "assistant", "kind": "notice", "content": "The free demo has used all 200 questions for today."},
]


def test_history_keeps_questions_sql_and_answers_but_not_notices():
    text = build_history(MESSAGES, carried="Earlier we looked at ratings.")
    assert text.startswith("Summary of the previous chat:\nEarlier we looked at ratings.")
    assert "SQL used: SELECT COUNT(*) FROM public.rides" in text and "Hi! Ask me about rides." in text
    assert "200 questions" not in text


def test_history_only_keeps_the_last_turns():
    many = []
    for i in range(10):
        many += [{"role": "user", "content": f"question {i}"}, {"role": "assistant", "kind": "answer", "content": f"answer {i}"}]
    text = build_history(many, turns=3)
    assert "question 6" not in text and "question 7" in text and "question 9" in text


def test_transcript_includes_query_results_for_reports():
    text = build_transcript(MESSAGES)
    assert "QUERY RESULT:\ncount\n61073" in text and "200 questions" not in text


def test_only_real_answers_count_towards_the_chat_limit():
    assert count_answers(MESSAGES) == 2  # the limit notice doesn't use up a question


# --- analyst-style answer -----------------------------------------------------------------

def test_answer_prompt_asks_for_the_analyst_structure():
    prompt = sa.answer_prompt("q", "SELECT 1", "x\n1")
    for part in ("**bold**", "Key insights", "What it means", "Caveats", "You could also ask"):
        assert part in prompt
    assert "Never invent" in prompt


# --- saving chats ---------------------------------------------------------------------------

def test_store_is_a_safe_no_op_without_the_writer_login(monkeypatch):
    monkeypatch.setattr(config, "WRITER_CONFIG", None)
    assert conversations.upsert_user("a@b.com", "A") is None
    assert conversations.list_conversations(1) == []
    assert conversations.load_conversation("x", 1) is None


@pytest.mark.parametrize("question, title", [
    ("How many rides?", "How many rides?"),
    ("word " * 30, ("word " * 12).strip()[:59].rstrip() + "…"),
])
def test_chat_titles_are_short(question, title):
    assert conversations.make_title(question) == title

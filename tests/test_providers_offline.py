"""
Offline tests for step 1 (providers, own keys, usage limits). No AI calls, no database:
a fake model and a fake database stand in for the real ones.
"""
import pytest

import agents.sql_analyst as sa
from agents.graph import run_agent
from utils import config, llm_pick, usage
from utils.providers import LLM, LLMError, LLMResult, Usage, estimate_cost

USER_KEY = "sk-test-USER-KEY-123"


class FakeLLM(LLM):
    def __init__(self, provider, model, fail=False, intent="data", prompts=None):
        super().__init__()
        self.provider, self.model, self.fail, self.intent = provider, model, fail, intent
        self.prompts = prompts if prompts is not None else []

    def text(self, prompt):
        self.prompts.append(prompt)
        self.last_usage = Usage(100, 20)
        return LLMResult("There are 2,697 active vehicles.", self.last_usage)

    def structured(self, prompt, schema):
        self.prompts.append(prompt)
        if self.fail:
            raise LLMError("quota")
        self.last_usage = Usage(2000, 80)
        sql = "SELECT COUNT(*) AS n FROM public.vehicles WHERE is_active" if self.intent == "data" else ""
        return schema(intent=self.intent, curated_ques="How many vehicles are active?", sql=sql), self.last_usage

    def stream(self, prompt):
        yield "There are "
        yield "2,697."
        self.last_usage = Usage(100, 5)


class FakeDB:
    dialect = "PostgreSQL"
    description = "a test ride-hailing database"
    sql_rules = "- Use public.<table>.\n"

    def prompt_context(self):
        return "Table: vehicles\n  Column: is_active, Data Type: boolean"

    def execute_sql(self, query):
        return "n\n2697"


@pytest.fixture
def fake(monkeypatch):
    calls = {"get_llm": [], "usage": [], "prompts": [], "intent": "data"}
    failing_jobs = set()

    def fake_get_llm(job, provider="gemini", api_key=None):
        calls["get_llm"].append((job, provider, api_key))
        return FakeLLM(provider, f"{provider}-{job}", fail=job in failing_jobs,
                       intent=calls["intent"], prompts=calls["prompts"])

    monkeypatch.setattr(sa, "get_llm", fake_get_llm)
    monkeypatch.setattr(sa, "get_db", lambda: FakeDB())
    monkeypatch.setattr(sa, "record_usage", lambda **kw: calls["usage"].append(kw))
    calls["failing_jobs"] = failing_jobs
    return calls


def test_agent_runs_end_to_end_with_chosen_provider(fake):
    state = run_agent("how many active vehicles?", provider="claude")
    assert state["final_answer"] == "There are 2,697 active vehicles."
    assert state["provider"] == "claude"
    assert {p for _, p, _ in fake["get_llm"]} == {"claude"}


def test_user_key_reaches_the_model_but_never_the_state(fake):
    state = run_agent("how many active vehicles?", provider="openai", api_key=USER_KEY)
    assert all(key == USER_KEY for _, _, key in fake["get_llm"])
    assert USER_KEY not in repr(state)  # not stored anywhere in the graph state
    assert all(u["own_key"] for u in fake["usage"])


def test_sql_fallback_model_used_when_main_model_fails(fake):
    fake["failing_jobs"].add("sql")
    state = run_agent("how many active vehicles?")
    assert state["generated_sql_query"].startswith("SELECT COUNT(*)")
    assert ("sql_fallback", "gemini", None) in fake["get_llm"]
    assert [u["job"] for u in fake["usage"]] == ["sql_fallback", "answer"]


def test_error_surfaces_when_every_sql_model_fails(fake):
    fake["failing_jobs"].update({"sql", "sql_fallback"})
    with pytest.raises(LLMError):
        run_agent("how many active vehicles?")


def test_usage_logged_for_each_ai_call(fake):
    run_agent("how many active vehicles?")
    assert [(u["job"], u["usage"]) for u in fake["usage"]] == [("sql", Usage(2000, 80)), ("answer", Usage(100, 20))]
    assert not any(u["own_key"] for u in fake["usage"])


def test_streamed_answer_logs_usage_after_streaming(fake):
    text = "".join(sa.stream_final_answer({"provider": "gemini", "user_question": "q"}, session_id="s1"))
    assert text == "There are 2,697."
    assert fake["usage"][-1]["usage"] == Usage(100, 5) and fake["usage"][-1]["session_id"] == "s1"


# --- daily free limit (in-memory fallback, no database) ---------------------------------

def test_daily_free_limit_stops_at_the_cap(monkeypatch):
    monkeypatch.setattr(config, "WRITER_CONFIG", None)
    monkeypatch.setattr(usage, "_memory_counts", {})
    results = [usage.try_use_free_question(limit=3) for _ in range(5)]
    assert results == [(True, 1), (True, 2), (True, 3), (False, 3), (False, 3)]
    assert usage.free_questions_used_today() == 3


# --- model registry and cost --------------------------------------------------------------

def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError):
        llm_pick.get_llm("sql", "not-a-provider")


def test_missing_owner_key_gives_a_clear_message(monkeypatch):
    llm_pick._owner_llm.cache_clear()
    monkeypatch.setattr(config, "OPENAI_API_KEY", None)
    with pytest.raises(LLMError, match="Add your own key"):
        llm_pick.get_llm("sql", "openai")
    llm_pick._owner_llm.cache_clear()


def test_user_key_clients_are_not_cached():
    a = llm_pick.get_llm("answer", "claude", api_key=USER_KEY)
    b = llm_pick.get_llm("answer", "claude", api_key=USER_KEY)
    assert a is not b
    assert a.model == "claude-sonnet-5-5"


@pytest.mark.parametrize("tier, sql_model", [
    ("claude_fable", "claude-fable-5-2"), ("claude_opus", "claude-opus-5-5"),
    ("claude", "claude-sonnet-5-5"), ("claude_haiku", "claude-haiku-5-5"),
])
def test_every_claude_level_builds_its_model_with_the_users_key(tier, sql_model):
    llm = llm_pick.get_llm("sql", tier, api_key=USER_KEY)
    assert llm.model == sql_model and llm.provider == "claude"
    assert llm_pick.owner_key(tier) == config.ANTHROPIC_API_KEY


def test_cost_estimates():
    assert estimate_cost("claude-sonnet-5-5", Usage(1_000_000, 0)) == pytest.approx(2.00)
    assert estimate_cost("claude-haiku-5-5", Usage(0, 1_000_000)) == pytest.approx(0.50)
    assert estimate_cost("gemini-3.5-flash-lite", Usage(5000, 500), free=True) == 0.0

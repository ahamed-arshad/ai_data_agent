"""
Which AI model does which job, for each provider.

    get_llm("sql", provider="claude", api_key=user_key)

Jobs:
- "sql"          writes the SQL (needs the most accuracy)
- "sql_fallback" used if the "sql" model fails (quota, outage)
- "answer"       writes the analyst-style answer

A user's own key is passed in per call and never stored. Without one, the app owner's key
from .env / Streamlit secrets is used (for Gemini that's the free demo key).
"""
from __future__ import annotations

from functools import lru_cache

from utils import config
from utils.providers.base import LLM, LLMError

PROVIDERS = {
    "gemini": "Gemini (free)",
    "claude": "Claude",
    "openai": "OpenAI",
}

MODELS: dict[str, dict[str, str]] = {
    "gemini": {"sql": "gemini-3.5-flash-lite", "sql_fallback": "gemini-3.8-flash", "answer": "gemini-3.5-flash-lite"},
    "claude": {"sql": "claude-sonnet-5-5", "sql_fallback": "claude-haiku-5-5", "answer": "claude-haiku-5-5"},
    "openai": {"sql": "gpt-6.1-terra", "sql_fallback": "gpt-6-luna", "answer": "gpt-6-luna"},
    # Not shown in the app: Claude Haiku 5.5 for every job, to test the cheapest Claude setup.
    "claude_haiku": {"sql": "claude-haiku-5-5", "sql_fallback": "claude-haiku-5-5", "answer": "claude-haiku-5-5"},
}

# Claude effort per job: SQL needs care; the answer is writing, not reasoning.
CLAUDE_EFFORT = {"sql": "medium", "sql_fallback": "medium", "answer": "low"}


def owner_key(provider: str) -> str | None:
    return {
        "gemini": config.GEMINI_API_KEY,
        "claude": config.ANTHROPIC_API_KEY,
        "claude_haiku": config.ANTHROPIC_API_KEY,
        "openai": config.OPENAI_API_KEY,
    }.get(provider)


def _build(job: str, provider: str, api_key: str) -> LLM:
    model = MODELS[provider][job]
    if provider in ("claude", "claude_haiku"):
        from utils.providers.claude import ClaudeLLM

        return ClaudeLLM(model, api_key, effort=CLAUDE_EFFORT[job])

    from utils.providers.langchain_llm import LangChainLLM

    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        # flash-lite uses fixed sampling and ignores temperature (it only emits a warning)
        extra = {} if "lite" in model else {"temperature": 0}
        chat = ChatGoogleGenerativeAI(model=model, google_api_key=api_key, max_retries=2, timeout=60, **extra)
        return LangChainLLM("gemini", model, chat)

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        chat = ChatOpenAI(model=model, api_key=api_key, max_retries=2, timeout=60)
        return LangChainLLM("openai", model, chat)

    raise ValueError(f"Unknown provider: {provider}")


@lru_cache(maxsize=None)
def _owner_llm(job: str, provider: str) -> LLM:
    key = owner_key(provider)
    if not key:
        raise LLMError(f"No {PROVIDERS.get(provider, provider)} API key is set up. Add your own key in the sidebar.")
    return _build(job, provider, key)


def get_llm(job: str, provider: str = "gemini", api_key: str | None = None) -> LLM:
    if provider not in MODELS:
        raise ValueError(f"Unknown provider: {provider}. Use one of {list(MODELS)}.")
    if job not in MODELS[provider]:
        raise ValueError(f"Unknown job: {job}.")
    if api_key:  # a user's own key: build fresh, never cache it
        return _build(job, provider, api_key)
    return _owner_llm(job, provider)


if __name__ == "__main__":
    import sys

    provider = sys.argv[1] if len(sys.argv) > 1 else "gemini"
    for job in ("sql", "answer"):
        llm = get_llm(job, provider)
        result = llm.text("What is the capital of France? One word.")
        print(f"{provider}/{job} ({llm.model}) -> {result.text!r}  tokens={result.usage}")

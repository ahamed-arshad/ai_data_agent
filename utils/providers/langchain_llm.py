"""Gemini and OpenAI through LangChain chat models, behind the shared LLM interface."""
from __future__ import annotations

from collections.abc import Iterator

from pydantic import BaseModel

from utils.providers.base import LLM, LLMError, LLMResult, Usage


def _usage(message) -> Usage:
    meta = getattr(message, "usage_metadata", None) or {}
    return Usage(int(meta.get("input_tokens", 0) or 0), int(meta.get("output_tokens", 0) or 0))


def _friendly(provider: str, error: Exception) -> LLMError:
    text = str(error).lower()
    name = {"gemini": "Gemini", "openai": "OpenAI"}.get(provider, provider)
    if "api key" in text or "api_key" in text or "401" in text or "unauthorized" in text or "permission" in text:
        return LLMError(f"Your {name} API key was rejected. Check it and try again.")
    if "quota" in text or "resource_exhausted" in text or "429" in text or "rate limit" in text:
        return LLMError(f"{name} is out of quota for now. Try again later, or add your own key.")
    if "insufficient" in text or "billing" in text:
        return LLMError(f"This {name} account is out of credit.")
    return LLMError(f"{name} had a problem answering. Try again shortly.")


class LangChainLLM(LLM):
    def __init__(self, provider: str, model: str, chat_model):
        super().__init__()
        self.provider = provider
        self.model = model
        self.chat = chat_model

    def text(self, prompt: str) -> LLMResult:
        try:
            message = self.chat.invoke(prompt)
        except Exception as e:  # provider SDKs raise many types; show a safe message
            raise _friendly(self.provider, e) from None
        self.last_usage = _usage(message)
        return LLMResult(message.text.strip(), self.last_usage)

    def structured(self, prompt: str, schema: type[BaseModel]) -> tuple[BaseModel, Usage]:
        try:
            out = self.chat.with_structured_output(schema, include_raw=True).invoke(prompt)
        except Exception as e:
            raise _friendly(self.provider, e) from None
        self.last_usage = _usage(out.get("raw"))
        if out.get("parsed") is None:
            raise LLMError("The AI's reply didn't match the expected format. Try again.")
        return out["parsed"], self.last_usage

    def stream(self, prompt: str) -> Iterator[str]:
        self.last_usage = Usage()
        total = None
        try:
            for chunk in self.chat.stream(prompt):
                total = chunk if total is None else total + chunk
                if chunk.text:
                    yield chunk.text
        except Exception as e:
            raise _friendly(self.provider, e) from None
        if total is not None:
            self.last_usage = _usage(total)

"""Claude through Anthropic's official Python SDK."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import anthropic
from pydantic import BaseModel

from utils.providers.base import LLM, LLMError, LLMResult, Usage

# Server-side refusal fallback (beta): if a Sonnet 5.5 request is declined by a safety
# classifier, the API re-runs it on a fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
SUPPORTS_FALLBACK = {"claude-sonnet-5-5"}  # Haiku 5.5 has no server-side fallback


@contextmanager
def _friendly_errors():
    """Turn SDK exceptions into short messages that are safe to show to users (never the key)."""
    try:
        yield
    except anthropic.AuthenticationError:
        raise LLMError("Your Claude API key was rejected. Check it and try again.") from None
    except anthropic.PermissionDeniedError:
        raise LLMError("This Claude API key isn't allowed to use this model.") from None
    except anthropic.RateLimitError:
        raise LLMError("Claude is rate-limiting this key right now. Wait a minute and try again.") from None
    except anthropic.BadRequestError as e:
        text = str(e).lower()
        if "credit" in text or "spend" in text or "billing" in text:
            raise LLMError("This Claude account is out of credit or reached its spend limit.") from None
        raise LLMError(f"Claude rejected the request: {e.message}") from None
    except anthropic.APIConnectionError:
        raise LLMError("Couldn't reach Claude. Check the internet connection.") from None
    except anthropic.APIStatusError as e:
        raise LLMError(f"Claude had a problem ({e.status_code}). Try again shortly.") from None


def _usage(message) -> Usage:
    return Usage(message.usage.input_tokens, message.usage.output_tokens)


def _check_stop(message) -> None:
    if message.stop_reason == "refusal":
        raise LLMError("Claude declined this request. Try rephrasing the question.")


class ClaudeLLM(LLM):
    provider = "claude"

    def __init__(self, model: str, api_key: str, effort: str = "medium", max_tokens: int = 16000):
        super().__init__()
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        # Fable and Opus think longer at high effort, so they get more time before a timeout.
        timeout = 90.0 if ("sonnet" in model or "haiku" in model) else 240.0
        self.client = anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=2)

    def _base(self, prompt: str) -> dict:
        return dict(
            model=self.model,
            max_tokens=self.max_tokens,
            output_config={"effort": self.effort},
            messages=[{"role": "user", "content": prompt}],
        )

    def text(self, prompt: str) -> LLMResult:
        with _friendly_errors():
            message = self.client.messages.create(**self._base(prompt))
        _check_stop(message)
        self.last_usage = _usage(message)
        text = "".join(b.text for b in message.content if b.type == "text")
        return LLMResult(text.strip(), self.last_usage)

    def structured(self, prompt: str, schema: type[BaseModel]) -> tuple[BaseModel, Usage]:
        with _friendly_errors():
            if self.model in SUPPORTS_FALLBACK:
                message = self.client.beta.messages.parse(
                    **self._base(prompt), output_format=schema, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                message = self.client.messages.parse(**self._base(prompt), output_format=schema)
        _check_stop(message)
        self.last_usage = _usage(message)
        if message.parsed_output is None:
            raise LLMError("Claude's reply didn't match the expected format. Try again.")
        return message.parsed_output, self.last_usage

    def stream(self, prompt: str) -> Iterator[str]:
        self.last_usage = Usage()
        with _friendly_errors():
            with self.client.messages.stream(**self._base(prompt)) as stream:
                yield from stream.text_stream
                final = stream.get_final_message()
        _check_stop(final)
        self.last_usage = _usage(final)

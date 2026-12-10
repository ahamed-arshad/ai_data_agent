"""
One small interface for every AI provider, so the agent never cares which company runs a job.

Each provider file (gemini.py, claude.py, openai_provider.py) implements LLM with three calls:
- text(prompt)              -> LLMResult      (plain answer)
- structured(prompt, Model) -> (Model, Usage) (validated Pydantic object)
- stream(prompt)            -> iterator of text pieces; usage is available afterwards in .last_usage
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field

from pydantic import BaseModel


class LLMError(Exception):
    """A provider failed (quota, bad key, refusal...). The message is safe to show to users."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens)


@dataclass
class LLMResult:
    text: str
    usage: Usage = field(default_factory=Usage)


class LLM(ABC):
    provider: str
    model: str

    def __init__(self) -> None:
        self.last_usage = Usage()

    @abstractmethod
    def text(self, prompt: str) -> LLMResult: ...

    @abstractmethod
    def structured(self, prompt: str, schema: type[BaseModel]) -> tuple[BaseModel, Usage]: ...

    @abstractmethod
    def stream(self, prompt: str) -> Iterator[str]: ...


# USD per 1M tokens (input, output), from the providers' published prices (late 2026).
# Used only to estimate cost in app.usage_events; the free Gemini tier is billed at $0.
PRICES: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
}


def estimate_cost(model: str, usage: Usage, free: bool = False) -> float:
    if free or model not in PRICES:
        return 0.0
    price_in, price_out = PRICES[model]
    return (usage.input_tokens * price_in + usage.output_tokens * price_out) / 1_000_000

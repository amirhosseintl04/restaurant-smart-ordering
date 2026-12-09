"""LLM and embedding ports (SAD 9.7, QA-M2).

Conversation depends only on these two interfaces. Implementations live in
`infrastructure/llm/`: a configurable OpenAI-compatible client and a deterministic stub for
tests. The LLM never decides prices, availability or which suggestion to show (SAD 9, ADR-07).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class LLMResult:
    """A structured completion: the parsed JSON plus what is logged for every call (SAD 9.7)."""

    data: Mapping[str, Any]
    prompt_version: str
    latency_ms: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class LLMError(Exception):
    """The provider timed out, was unreachable, or returned an unusable answer (SAD 9.5)."""


class LLMProvider(Protocol):
    async def complete_structured(
        self,
        messages: Sequence[ChatMessage],
        json_schema: Mapping[str, Any],
        *,
        timeout: float,
        prompt_version: str,
    ) -> LLMResult:
        """Return JSON that conforms to `json_schema`; raise `LLMError` otherwise."""
        ...


class EmbeddingProvider(Protocol):
    @property
    def dimension(self) -> int:
        """Vector size; fixed per deployment (setting EMBEDDING_DIM)."""
        ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector of `dimension` floats per text, in order; raise `LLMError` on failure."""
        ...

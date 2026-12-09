"""Deterministic stubs for tests and the offline demo (SAD 9.7)."""

import hashlib
import math
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

from conversation_service.application.llm_ports import ChatMessage, LLMError, LLMResult

_TOKEN = re.compile(r"\w+", re.UNICODE)


class StubEmbeddingProvider:
    """Hash-based bag-of-tokens embedding: same text gives the same unit vector, and shared
    tokens raise the cosine similarity."""

    def __init__(self, dimension: int = 1024) -> None:
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self._dimension
        for token in _TOKEN.findall(text.lower()) or [text]:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self._dimension
            vector[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in vector))
        if norm == 0.0:  # opposite signs cancelled out: fall back to a fixed axis
            vector[0], norm = 1.0, 1.0
        return [x / norm for x in vector]


class StubLLMProvider:
    """Returns a canned structured answer, or raises `LLMError` when `fail` is set."""

    def __init__(self, answer: Mapping[str, Any] | None = None, *, fail: bool = False) -> None:
        self.answer: Mapping[str, Any] = answer if answer is not None else {}
        self.fail = fail
        self.calls: list[Sequence[ChatMessage]] = []

    async def complete_structured(
        self,
        messages: Sequence[ChatMessage],
        json_schema: Mapping[str, Any],
        *,
        timeout: float,
        prompt_version: str,
    ) -> LLMResult:
        started = time.monotonic()
        self.calls.append(messages)
        if self.fail:
            raise LLMError("stub LLM configured to fail")
        return LLMResult(
            data=self.answer,
            prompt_version=prompt_version,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

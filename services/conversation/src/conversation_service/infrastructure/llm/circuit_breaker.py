"""Circuit breaker around any `LLMProvider` (SAD 6.3, 9.5).

After `failure_threshold` consecutive `LLMError`s the circuit opens for `open_seconds`; calls
fail fast with `LLMError` so the caller uses its rule-based fallback. After the window one
trial call is let through (half-open): success closes the circuit, failure reopens it.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from conversation_service.application.llm_ports import (
    ChatMessage,
    LLMError,
    LLMProvider,
    LLMResult,
)
from platform_lib.logs import get_logger

logger = get_logger(__name__)


class CircuitOpenError(LLMError):
    """The breaker is open; the provider was not called."""


class CircuitBreakerLLMProvider:
    def __init__(
        self,
        inner: LLMProvider,
        *,
        failure_threshold: int = 5,
        open_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner = inner
        self._threshold = failure_threshold
        self._open_seconds = open_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        return self._opened_at is not None and self._clock() - self._opened_at < self._open_seconds

    async def complete_structured(
        self,
        messages: Sequence[ChatMessage],
        json_schema: Mapping[str, Any],
        *,
        timeout: float,
        prompt_version: str,
    ) -> LLMResult:
        if self.is_open:
            raise CircuitOpenError("LLM circuit is open")
        try:
            result = await self._inner.complete_structured(
                messages, json_schema, timeout=timeout, prompt_version=prompt_version
            )
        except LLMError:
            self._failures += 1
            if self._failures >= self._threshold:
                self._opened_at = self._clock()
                logger.warning("llm_circuit_opened", failures=self._failures)
            raise
        self._failures = 0
        self._opened_at = None
        return result

"""OpenAI-compatible LLM and embedding clients over httpx (SAD 9.5, 9.7, ADR-07).

Base URL, models, key and timeout come only from settings; there is no provider-specific
branch. Any timeout, transport error, non-2xx status, non-JSON body or schema mismatch is an
`LLMError`. Logged per call: model, prompt version, latency, token counts. The API key and the
message text are never logged (SAD 13.1).
"""

import json
import time
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from conversation_service.application.llm_ports import ChatMessage, LLMError, LLMResult
from conversation_service.infrastructure.llm.schema_check import schema_violation
from platform_lib.logs import get_logger

logger = get_logger(__name__)


def _client(
    base_url: str, api_key: str | None, timeout: float, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    return httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        headers=headers,
        timeout=timeout,
        transport=transport,
        trust_env=False,
    )


async def _post_json(
    client: httpx.AsyncClient, path: str, payload: Mapping[str, Any], timeout: float | None
) -> Any:
    try:
        if timeout is None:
            response = await client.post(path, json=payload)
        else:
            response = await client.post(path, json=payload, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise LLMError(f"timeout calling {path}") from exc
    except httpx.HTTPError as exc:
        raise LLMError(f"transport error calling {path}: {type(exc).__name__}") from exc
    if response.status_code >= 400:
        raise LLMError(f"{path} answered HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError as exc:
        raise LLMError(f"{path} returned a non-JSON body") from exc


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _usage(body: Any) -> dict[str, Any]:
    usage = body.get("usage") if isinstance(body, dict) else None
    return usage if isinstance(usage, dict) else {}


class OpenAICompatibleLLMProvider:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._client = _client(base_url, api_key, timeout, transport)

    async def complete_structured(
        self,
        messages: Sequence[ChatMessage],
        json_schema: Mapping[str, Any],
        *,
        timeout: float,
        prompt_version: str,
    ) -> LLMResult:
        payload = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": str(json_schema.get("title") or "structured_answer"),
                    "schema": dict(json_schema),
                    "strict": True,
                },
            },
        }
        started = time.monotonic()
        try:
            body = await _post_json(self._client, "/chat/completions", payload, timeout)
            result = self._parse(body, json_schema, prompt_version, started)
        except LLMError as exc:
            logger.warning(
                "llm_call_failed",
                model=self._model,
                prompt_version=prompt_version,
                latency_ms=int((time.monotonic() - started) * 1000),
                error=str(exc),
            )
            raise
        logger.info(
            "llm_call",
            model=self._model,
            prompt_version=prompt_version,
            latency_ms=result.latency_ms,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
        )
        return result

    @staticmethod
    def _parse(
        body: Any, schema: Mapping[str, Any], prompt_version: str, started: float
    ) -> LLMResult:
        try:
            data = json.loads(body["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMError("completion is not valid structured JSON") from exc
        problem = schema_violation(data, schema)
        if problem:
            raise LLMError(f"completion violates the schema: {problem}")
        usage = _usage(body)
        return LLMResult(
            data=data,
            prompt_version=prompt_version,
            latency_ms=int((time.monotonic() - started) * 1000),
            prompt_tokens=_int_or_none(usage.get("prompt_tokens")),
            completion_tokens=_int_or_none(usage.get("completion_tokens")),
        )

    async def aclose(self) -> None:
        await self._client.aclose()


class OpenAICompatibleEmbeddingProvider:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        dimension: int,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._dimension = dimension
        self._client = _client(base_url, api_key, timeout, transport)

    @property
    def dimension(self) -> int:
        return self._dimension

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        started = time.monotonic()
        # `dimensions` is deliberately not sent: not every compatible API accepts it.
        body = await _post_json(
            self._client, "/embeddings", {"model": self._model, "input": list(texts)}, None
        )
        try:
            rows = sorted(body["data"], key=lambda row: row["index"])
            vectors = [[float(x) for x in row["embedding"]] for row in rows]
        except (KeyError, TypeError, ValueError) as exc:
            raise LLMError("embeddings response has an unexpected shape") from exc
        if len(vectors) != len(texts):
            raise LLMError(f"expected {len(texts)} vectors, got {len(vectors)}")
        for vector in vectors:
            if len(vector) != self._dimension:
                raise LLMError(
                    f"embedding size {len(vector)} differs from EMBEDDING_DIM {self._dimension}"
                )
        logger.info(
            "embedding_call",
            model=self._model,
            count=len(texts),
            latency_ms=int((time.monotonic() - started) * 1000),
            prompt_tokens=_int_or_none(_usage(body).get("prompt_tokens")),
        )
        return vectors

    async def aclose(self) -> None:
        await self._client.aclose()

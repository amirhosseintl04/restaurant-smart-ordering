"""LLM providers: OpenAI-compatible client (MockTransport), stubs, factory, circuit breaker."""

import asyncio
import io
import json
import math

import httpx
import pytest

from conversation_service.api.settings import ConversationSettings
from conversation_service.application.llm_ports import ChatMessage, LLMError
from conversation_service.infrastructure.llm.circuit_breaker import (
    CircuitBreakerLLMProvider,
    CircuitOpenError,
)
from conversation_service.infrastructure.llm.factory import (
    build_embedding_provider,
    build_llm_provider,
)
from conversation_service.infrastructure.llm.openai_compatible import (
    OpenAICompatibleEmbeddingProvider,
    OpenAICompatibleLLMProvider,
)
from conversation_service.infrastructure.llm.stub import StubEmbeddingProvider, StubLLMProvider
from platform_lib.logs import configure_logging

SECRET = "sk-super-secret-key"
SCHEMA = {
    "type": "object",
    "title": "answer",
    "properties": {
        "intent": {"type": "string"},
        "ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["intent"],
    "additionalProperties": False,
}
MESSAGES = [ChatMessage("user", "یه همبرگر میخوام")]


def run(coro):
    return asyncio.run(coro)


def llm(handler) -> OpenAICompatibleLLMProvider:
    return OpenAICompatibleLLMProvider(
        base_url="https://llm.test/v1/",
        api_key=SECRET,
        model="m-1",
        transport=httpx.MockTransport(handler),
    )


def embedder(handler, dim: int = 3) -> OpenAICompatibleEmbeddingProvider:
    return OpenAICompatibleEmbeddingProvider(
        base_url="https://llm.test/v1",
        api_key=SECRET,
        model="e-1",
        dimension=dim,
        transport=httpx.MockTransport(handler),
    )


def completion(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 4},
        },
    )


def call(provider):
    return provider.complete_structured(MESSAGES, SCHEMA, timeout=2, prompt_version="p-1")


def test_completion_success_sends_schema_and_auth() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return completion('{"intent": "order", "ids": ["p_1"]}')

    result = run(call(llm(handler)))
    assert result.data == {"intent": "order", "ids": ["p_1"]}
    assert (result.prompt_version, result.prompt_tokens, result.completion_tokens) == ("p-1", 11, 4)
    request = seen[0]
    assert str(request.url) == "https://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {SECRET}"
    body = json.loads(request.content)
    assert body["model"] == "m-1"
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA


def test_completion_timeout_is_llm_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMError, match="timeout"):
        run(call(llm(handler)))


def test_completion_http_500_is_llm_error() -> None:
    with pytest.raises(LLMError, match="500"):
        run(call(llm(lambda request: httpx.Response(500, text="boom"))))


@pytest.mark.parametrize(
    "content", ["not json", '{"ids": []}', '{"intent": 5}', '{"intent": "x", "extra": 1}', "[]"]
)
def test_completion_malformed_or_schema_mismatch_is_llm_error(content: str) -> None:
    with pytest.raises(LLMError):
        run(call(llm(lambda request: completion(content))))


def test_completion_non_json_body_is_llm_error() -> None:
    with pytest.raises(LLMError):
        run(call(llm(lambda request: httpx.Response(200, text="<html>"))))


def test_embeddings_success_orders_by_index_and_sends_no_dimensions() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0, 1, 0]},
                    {"index": 0, "embedding": [1, 0, 0]},
                ]
            },
        )

    vectors = run(embedder(handler).embed(["a", "b"]))
    assert vectors == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    body = json.loads(seen[0].content)
    assert body == {"model": "e-1", "input": ["a", "b"]}
    assert seen[0].headers["authorization"] == f"Bearer {SECRET}"


def test_embeddings_wrong_vector_size_is_llm_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 2]}]})

    with pytest.raises(LLMError, match="EMBEDDING_DIM"):
        run(embedder(handler).embed(["a"]))


def test_embeddings_http_error_and_bad_shape() -> None:
    with pytest.raises(LLMError):
        run(embedder(lambda request: httpx.Response(503)).embed(["a"]))
    with pytest.raises(LLMError):
        run(embedder(lambda request: httpx.Response(200, json={"oops": 1})).embed(["a"]))


def test_api_key_never_logged() -> None:
    stream = io.StringIO()
    configure_logging("conversation-service", "DEBUG", stream)
    run(call(llm(lambda request: completion('{"intent": "order"}'))))
    with pytest.raises(LLMError):
        run(call(llm(lambda request: httpx.Response(500))))
    output = stream.getvalue()
    assert "llm_call" in output
    assert "prompt_version" in output
    assert SECRET not in output
    assert "همبرگر" not in output


def test_stub_embedding_is_deterministic_unit_length_and_overlap_aware() -> None:
    stub = StubEmbeddingProvider(64)
    first, again, similar, other = run(
        stub.embed(["همبرگر مرغ", "همبرگر مرغ", "همبرگر گوشت", "نوشابه خانواده بزرگ"])
    )
    assert first == again
    assert len(first) == stub.dimension == 64
    assert math.isclose(math.sqrt(sum(x * x for x in first)), 1.0)

    def cos(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert cos(first, similar) > cos(first, other)


def test_stub_llm_canned_answer_and_failure() -> None:
    stub = StubLLMProvider({"intent": "order"})
    assert run(call(stub)).data == {"intent": "order"}
    assert len(stub.calls) == 1
    stub.fail = True
    with pytest.raises(LLMError):
        run(call(stub))


def settings(**env: str) -> ConversationSettings:
    return ConversationSettings(
        service_name="conversation-service", order_base_url="http://order", **env
    )  # type: ignore[arg-type]


def test_factory_stub_is_default() -> None:
    conf = settings()
    assert isinstance(build_llm_provider(conf), StubLLMProvider)
    embeddings = build_embedding_provider(conf)
    assert isinstance(embeddings, StubEmbeddingProvider)
    assert embeddings.dimension == 1024


def test_factory_openai_builds_clients_and_requires_config() -> None:
    conf = settings(
        llm_provider="openai",
        llm_api_base="https://llm.test/v1",
        llm_api_key=SECRET,
        llm_model="m",
        embedding_model="e",
        embedding_dim=8,
    )
    assert isinstance(build_llm_provider(conf)._inner, OpenAICompatibleLLMProvider)  # breaker
    built = build_embedding_provider(conf)
    assert isinstance(built, OpenAICompatibleEmbeddingProvider)
    assert built.dimension == 8
    assert SECRET not in repr(conf)

    with pytest.raises(ValueError, match="LLM_API_BASE"):
        build_llm_provider(settings(llm_provider="openai", llm_model="m"))
    with pytest.raises(ValueError, match="EMBEDDING_MODEL"):
        build_embedding_provider(settings(llm_provider="openai", llm_api_base="https://x/v1"))


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_circuit_breaker_opens_after_five_failures_and_recovers() -> None:
    clock = FakeClock()
    inner = StubLLMProvider({"intent": "order"}, fail=True)
    breaker = CircuitBreakerLLMProvider(inner, clock=clock)

    for _ in range(5):
        with pytest.raises(LLMError) as info:
            run(call(breaker))
        assert not isinstance(info.value, CircuitOpenError)
    assert breaker.is_open
    with pytest.raises(CircuitOpenError):
        run(call(breaker))
    assert len(inner.calls) == 5  # the open circuit did not reach the provider

    clock.now += 29
    assert breaker.is_open
    clock.now += 2  # 31 s: half-open, one trial call
    inner.fail = False
    assert run(call(breaker)).data == {"intent": "order"}
    assert not breaker.is_open


def test_circuit_breaker_success_resets_count_and_failed_trial_reopens() -> None:
    clock = FakeClock()
    inner = StubLLMProvider({"intent": "order"}, fail=True)
    breaker = CircuitBreakerLLMProvider(inner, clock=clock)
    for _ in range(4):
        with pytest.raises(LLMError):
            run(call(breaker))
    inner.fail = False
    run(call(breaker))  # resets the consecutive count
    inner.fail = True
    for _ in range(4):
        with pytest.raises(LLMError):
            run(call(breaker))
    assert not breaker.is_open
    with pytest.raises(LLMError):
        run(call(breaker))
    assert breaker.is_open
    clock.now += 31
    with pytest.raises(LLMError) as info:
        run(call(breaker))  # failed trial
    assert not isinstance(info.value, CircuitOpenError)
    assert breaker.is_open

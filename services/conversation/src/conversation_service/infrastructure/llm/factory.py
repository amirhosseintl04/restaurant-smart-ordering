"""Build the configured providers (SAD 9.7)."""

from conversation_service.api.settings import ConversationSettings
from conversation_service.application.extraction import (
    Extractor,
    LLMExtractor,
    RuleBasedExtractor,
)
from conversation_service.application.llm_ports import EmbeddingProvider, LLMProvider
from conversation_service.infrastructure.llm.circuit_breaker import CircuitBreakerLLMProvider
from conversation_service.infrastructure.llm.openai_compatible import (
    OpenAICompatibleEmbeddingProvider,
    OpenAICompatibleLLMProvider,
)
from conversation_service.infrastructure.llm.stub import StubEmbeddingProvider, StubLLMProvider


def _require(value: str | None, name: str) -> str:
    if not value:
        raise ValueError(f"{name} is required when LLM_PROVIDER=openai")
    return value


def _key(settings: ConversationSettings) -> str | None:
    return settings.llm_api_key.get_secret_value() if settings.llm_api_key else None


def build_llm_provider(settings: ConversationSettings) -> LLMProvider:
    """The configured provider, wrapped in the circuit breaker (SAD 6.3, 9.5)."""
    if settings.llm_provider == "stub":
        return StubLLMProvider()
    return CircuitBreakerLLMProvider(
        OpenAICompatibleLLMProvider(
            base_url=_require(settings.llm_api_base, "LLM_API_BASE"),
            api_key=_key(settings),
            model=_require(settings.llm_model, "LLM_MODEL"),
            timeout=settings.llm_timeout_seconds,
        )
    )


def build_extractor(settings: ConversationSettings) -> Extractor:
    """Rule-based extraction for `LLM_PROVIDER=stub`; otherwise the LLM extractor, which falls
    back to the rule-based one on `LLMError` or an open circuit (SAD 9.5)."""
    rules = RuleBasedExtractor()
    if settings.llm_provider == "stub":
        return rules
    return LLMExtractor(build_llm_provider(settings), rules, timeout=settings.llm_timeout_seconds)


def build_embedding_provider(settings: ConversationSettings) -> EmbeddingProvider:
    if settings.llm_provider == "stub":
        return StubEmbeddingProvider(settings.embedding_dim)
    return OpenAICompatibleEmbeddingProvider(
        base_url=_require(settings.llm_api_base, "LLM_API_BASE"),
        api_key=_key(settings),
        model=_require(settings.embedding_model, "EMBEDDING_MODEL"),
        dimension=settings.embedding_dim,
        timeout=settings.llm_timeout_seconds,
    )

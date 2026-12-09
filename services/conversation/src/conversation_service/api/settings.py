"""Conversation settings: the generic service variables plus its upstreams (SAD 12.3)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr

from platform_lib.settings import ServiceSettings


class ConversationSettings(ServiceSettings):
    order_base_url: str = Field(
        min_length=1, description="ORDER_BASE_URL, e.g. http://order-svc:8000 (compose)"
    )

    # LLM and embeddings (SAD 9.7): any OpenAI-compatible API, no provider-specific code.
    llm_provider: Literal["stub", "openai"] = Field(default="stub", description="LLM_PROVIDER")
    llm_api_base: str | None = Field(default=None, description="LLM_API_BASE, e.g. https://host/v1")
    llm_api_key: SecretStr | None = Field(default=None, description="LLM_API_KEY, never logged")
    llm_model: str | None = Field(default=None, description="LLM_MODEL")
    embedding_model: str | None = Field(default=None, description="EMBEDDING_MODEL")
    embedding_dim: int = Field(default=1024, ge=1, le=16000, description="EMBEDDING_DIM")
    llm_timeout_seconds: float = Field(default=8.0, gt=0, le=120, description="LLM_TIMEOUT_SECONDS")


@lru_cache(maxsize=1)
def get_conversation_settings() -> ConversationSettings:
    return ConversationSettings()  # type: ignore[call-arg]  # filled from the environment

"""Conversation settings: the generic service variables plus its upstreams (SAD 12.3)."""

from functools import lru_cache

from pydantic import Field

from platform_lib.settings import ServiceSettings


class ConversationSettings(ServiceSettings):
    order_base_url: str = Field(
        min_length=1, description="ORDER_BASE_URL, e.g. http://order-svc:8000 (compose)"
    )


@lru_cache(maxsize=1)
def get_conversation_settings() -> ConversationSettings:
    return ConversationSettings()  # type: ignore[call-arg]  # filled from the environment

"""Ports of the chat use case: the Order API and the conversation store (SAD 6.1, 8.1)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from conversation_service.domain.chat import OrderLine, PlacedOrder, RejectionReason


@dataclass(frozen=True, slots=True)
class OrderRejected:
    """Order refused the order for a business reason (409, 422, 403)."""

    reason: RejectionReason


class OrderUnavailableError(Exception):
    """Order timed out (3 s, SAD 6.3), is unreachable or failed on its side."""


class OrderGateway(Protocol):
    async def create_order(
        self,
        *,
        tenant_id: str,
        customer_ref: str,
        lines: Sequence[OrderLine],
        idempotency_key: str,
    ) -> PlacedOrder | OrderRejected:
        """Place the order; raises `OrderUnavailableError` on a technical failure."""
        ...


@dataclass(frozen=True, slots=True)
class InboundMessage:
    tenant_id: str
    channel: str
    external_user_id: str
    message_id: str
    text: str | None = None
    action_id: str | None = None
    suggestion_id: str | None = None

    @property
    def is_action(self) -> bool:
        return self.action_id is not None


class ConversationStore(Protocol):
    async def record_inbound(self, message: InboundMessage) -> str:
        """Create or reuse the session (tenant, channel, external user) and store the message
        once per `message_id`; returns the `session_id`."""
        ...

    async def record_reply(
        self,
        *,
        tenant_id: str,
        session_id: str,
        reply_to: str,
        text: str,
        order_id: str | None,
    ) -> None:
        """Store the outbound reply to `reply_to` once."""
        ...

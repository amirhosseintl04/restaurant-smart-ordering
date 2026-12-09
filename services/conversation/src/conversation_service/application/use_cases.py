"""The chat turn use case of the Iteration 1 skeleton (SAD 9.1, 9.6; backlog I1-09).

A button action gets a deterministic "not available yet" reply (actions come in Iteration 3).
A text message is recorded and the fixed fake order is forwarded to Order with the idempotency
key of ADR-16, so a resent `message_id` never creates a second order: Order replays the first
result. No LLM, retrieval or Identity call yet.
"""

from dataclasses import dataclass

from conversation_service.application.ports import (
    ConversationStore,
    InboundMessage,
    OrderGateway,
    OrderRejected,
)
from conversation_service.domain.chat import (
    ACTION_NOT_AVAILABLE_REPLY,
    FAKE_ORDER_LINES,
    PlacedOrder,
    clarification_reply,
    customer_ref,
    idempotency_key,
    order_placed_reply,
)


@dataclass(frozen=True, slots=True)
class ChatReply:
    """The SAD 9.6 response; `suggestion` and `quick_replies` stay empty in Iteration 1."""

    session_id: str
    reply: str
    order: PlacedOrder | None


async def handle_message(
    message: InboundMessage, store: ConversationStore, orders: OrderGateway
) -> ChatReply:
    """Process one turn. `OrderUnavailableError` propagates (503 upstream-unavailable)."""
    session_id = await store.record_inbound(message)

    if message.is_action:
        reply = ChatReply(session_id=session_id, reply=ACTION_NOT_AVAILABLE_REPLY, order=None)
    else:
        outcome = await orders.create_order(
            tenant_id=message.tenant_id,
            customer_ref=customer_ref(message.channel, message.external_user_id),
            lines=FAKE_ORDER_LINES,
            idempotency_key=idempotency_key(
                message.channel, message.external_user_id, message.message_id
            ),
        )
        if isinstance(outcome, OrderRejected):
            reply = ChatReply(
                session_id=session_id, reply=clarification_reply(outcome.reason), order=None
            )
        else:
            reply = ChatReply(
                session_id=session_id, reply=order_placed_reply(outcome), order=outcome
            )

    await store.record_reply(
        tenant_id=message.tenant_id,
        session_id=session_id,
        reply_to=message.message_id,
        text=reply.reply,
        order_id=reply.order.order_id if reply.order else None,
    )
    return reply

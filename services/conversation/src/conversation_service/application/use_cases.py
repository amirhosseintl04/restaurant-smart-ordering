"""The chat turn use case of the Iteration 1 skeleton (SAD 9.1, 9.6; backlog I1-09).

A button action goes to the suggestion service (accept and decline, SAD 9.4, ADR-07: no LLM);
any other action id gets a polite "not supported" reply.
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
from conversation_service.application.suggestions import SuggestionOffer, SuggestionService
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
    """The SAD 9.6 response; `suggestion` and `quick_replies` are set when one is offered."""

    session_id: str
    reply: str
    order: PlacedOrder | None
    suggestion: SuggestionOffer | None = None


async def handle_message(
    message: InboundMessage,
    store: ConversationStore,
    orders: OrderGateway,
    suggestions: SuggestionService | None = None,
) -> ChatReply:
    """Process one turn. `OrderUnavailableError` propagates (503 upstream-unavailable)."""
    session_id = await store.record_inbound(message)

    if message.is_action:
        result = await suggestions.handle_action(message, session_id) if suggestions else None
        if result is None:
            reply = ChatReply(session_id=session_id, reply=ACTION_NOT_AVAILABLE_REPLY, order=None)
        else:
            reply = ChatReply(session_id=session_id, reply=result.reply, order=result.order)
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
            offer = None
            if suggestions is not None and suggestions.enabled:
                offer = await suggestions.suggest_after_order(
                    tenant_id=message.tenant_id, session_id=session_id, order=outcome
                )
            text = order_placed_reply(outcome)
            if offer is not None:
                text = f"{text} {offer.sentence}"
            reply = ChatReply(session_id=session_id, reply=text, order=outcome, suggestion=offer)

    await store.record_reply(
        tenant_id=message.tenant_id,
        session_id=session_id,
        reply_to=message.message_id,
        text=reply.reply,
        order_id=reply.order.order_id if reply.order else None,
    )
    return reply

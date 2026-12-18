"""The chat turn use case (SAD 9.1, 9.6; backlog I1-09, I2-07).

A button action goes to the suggestion service (accept and decline, SAD 9.4, ADR-07: no LLM);
any other action id gets a polite "not supported" reply. A text message goes through the chat
pipeline (normalize, retrieve, extract, act), and an order is created in Order with the
idempotency key of ADR-16, so a resent `message_id` never creates a second order.
"""

from conversation_service.application.pipeline import ChatPipeline, ChatReply
from conversation_service.application.ports import ConversationStore, InboundMessage
from conversation_service.application.suggestions import SuggestionService
from conversation_service.domain.chat import ACTION_NOT_AVAILABLE_REPLY

__all__ = ["ChatReply", "handle_message"]


async def handle_message(
    message: InboundMessage,
    store: ConversationStore,
    pipeline: ChatPipeline,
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
        reply = await pipeline.handle_text(message, session_id)

    await store.record_reply(
        tenant_id=message.tenant_id,
        session_id=session_id,
        reply_to=message.message_id,
        text=reply.reply,
        order_id=reply.order.order_id if reply.order else None,
    )
    return reply

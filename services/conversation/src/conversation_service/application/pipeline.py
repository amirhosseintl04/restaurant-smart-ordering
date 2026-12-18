"""The chat pipeline for a text message (SAD 9.1, 10.1; ADR-07, ADR-16).

normalize -> retrieve candidates -> extract -> act by intent. The LLM (when configured) only
reads the message; prices, availability and totals come from the menu projection and from
Order, and the suggestion comes from the rule-based engine. Replies are fixed Persian
templates filled with those facts.

Not supported in this version (replied politely): remove an item, change a quantity and cancel,
because the contract has no internal cancel or edit endpoint for Conversation yet (D1-01).
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol

from conversation_service.application.extraction import Extractor, is_price_question
from conversation_service.application.ports import InboundMessage, OrderRejected
from conversation_service.application.retrieval import Candidate, MenuRetriever
from conversation_service.application.suggestions import SuggestionOffer, SuggestionService
from conversation_service.domain.chat import (
    OrderLine,
    PlacedOrder,
    clarification_reply,
    customer_ref,
    idempotency_key,
    order_placed_reply,
)
from conversation_service.domain.extraction import Extraction, Intent
from conversation_service.domain.normalization import normalize_text
from conversation_service.domain.replies import (
    NO_MATCH_REPLY,
    NO_ORDER_YET_REPLY,
    NOT_SUPPORTED_REPLY,
    OUT_OF_SCOPE_REPLY,
    item_unavailable_reply,
    no_info_reply,
    no_price_reply,
    order_status_reply,
    price_reply,
    unclear_items_reply,
    unmatched_part_sentence,
)


@dataclass(frozen=True, slots=True)
class ChatReply:
    """The SAD 9.6 response; `suggestion` and `quick_replies` are set when one is offered."""

    session_id: str
    reply: str
    order: PlacedOrder | None
    suggestion: SuggestionOffer | None = None


class PipelineOrders(Protocol):
    """The two Order calls the pipeline makes (create and read)."""

    async def create_order(
        self, *, tenant_id: str, customer_ref: str, lines: list[OrderLine], idempotency_key: str
    ) -> PlacedOrder | OrderRejected: ...

    async def get_order(self, *, tenant_id: str, order_id: str) -> PlacedOrder | OrderRejected: ...


class SessionOrders(Protocol):
    async def latest_order_id(self, tenant_id: str, session_id: str) -> str | None:
        """The order of the newest reply of this session that carried one."""
        ...


class ChatPipeline:
    def __init__(
        self,
        retriever: MenuRetriever,
        extractor: Extractor,
        orders: PipelineOrders,
        session_orders: SessionOrders,
        suggestions: SuggestionService | None = None,
    ) -> None:
        self._retriever = retriever
        self._extractor = extractor
        self._orders = orders
        self._session_orders = session_orders
        self._suggestions = suggestions

    async def handle_text(self, message: InboundMessage, session_id: str) -> ChatReply:
        text = message.text or ""
        tenant_id = message.tenant_id
        candidates = await self._retriever.retrieve(tenant_id, text)
        extraction = await self._extractor.extract(
            tenant_id, normalize_text(text, number_words=False), candidates
        )
        by_id = {c.product_id: c for c in candidates}
        match extraction.intent:
            case Intent.ADD_ITEMS:
                return await self._add_items(message, session_id, extraction, by_id)
            case Intent.ASK_INFO:
                return self._reply(session_id, self._answer_info(text, extraction, by_id))
            case Intent.ORDER_STATUS:
                return self._reply(session_id, await self._order_status(tenant_id, session_id))
            case Intent.OUT_OF_SCOPE:
                return self._reply(session_id, OUT_OF_SCOPE_REPLY)
            case _:  # remove_item, change_quantity, cancel_order
                return self._reply(session_id, NOT_SUPPORTED_REPLY)

    @staticmethod
    def _reply(session_id: str, text: str) -> ChatReply:
        return ChatReply(session_id=session_id, reply=text, order=None)

    async def _add_items(
        self,
        message: InboundMessage,
        session_id: str,
        extraction: Extraction,
        by_id: dict[str, Candidate],
    ) -> ChatReply:
        if extraction.needs_clarification:
            return self._reply(session_id, unclear_items_reply(extraction.unresolved_mentions))
        for item in extraction.items:
            candidate = by_id[item.product_id]
            if not candidate.is_available:  # flagged out in the projection (SAD 10.3)
                return self._reply(session_id, item_unavailable_reply(candidate.name))
        quantities: dict[str, int] = defaultdict(int)
        for item in extraction.items:
            quantities[item.product_id] += item.qty
        outcome = await self._orders.create_order(
            tenant_id=message.tenant_id,
            customer_ref=customer_ref(message.channel, message.external_user_id),
            lines=[OrderLine(product_id=p, qty=q) for p, q in quantities.items()],
            idempotency_key=idempotency_key(
                message.channel, message.external_user_id, message.message_id
            ),
        )
        if isinstance(outcome, OrderRejected):
            return self._reply(session_id, clarification_reply(outcome.reason))
        offer = None
        if self._suggestions is not None and self._suggestions.enabled:
            offer = await self._suggestions.suggest_after_order(
                tenant_id=message.tenant_id, session_id=session_id, order=outcome
            )
        reply = order_placed_reply(outcome)
        if offer is not None:
            reply = f"{reply} {offer.sentence}"
        if extraction.unmatched_mentions:
            reply = f"{reply} {unmatched_part_sentence(extraction.unmatched_mentions)}"
        return ChatReply(session_id=session_id, reply=reply, order=outcome, suggestion=offer)

    @staticmethod
    def _answer_info(text: str, extraction: Extraction, by_id: dict[str, Candidate]) -> str:
        """Facts come from the retrieved projection rows; the price is the menu price."""
        replies: list[str] = []
        for item in extraction.items:
            candidate = by_id.get(item.product_id)
            if candidate is None:
                continue
            if not is_price_question(text):
                replies.append(no_info_reply(candidate.name))
            elif candidate.display_price is None:
                replies.append(no_price_reply(candidate.name))
            else:
                replies.append(price_reply(candidate.name, candidate.display_price))
        return " ".join(replies) if replies else NO_MATCH_REPLY

    async def _order_status(self, tenant_id: str, session_id: str) -> str:
        order_id = await self._session_orders.latest_order_id(tenant_id, session_id)
        if order_id is None:
            return NO_ORDER_YET_REPLY
        order = await self._orders.get_order(tenant_id=tenant_id, order_id=order_id)
        if isinstance(order, OrderRejected):
            return NO_ORDER_YET_REPLY
        return order_status_reply(order.order_id, order.status)

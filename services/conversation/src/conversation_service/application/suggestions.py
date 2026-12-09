"""Suggestion use cases: offer after an order, accept and decline (SAD 9.1, 9.4, 10.1, 10.2).

ADR-07: the engine is rule-based and the button actions never reach the LLM. ADR-16: the
action ids are `accept_suggestion` and `decline_suggestion`; every amount comes from Order's
responses, and `added_amount` is the new order total minus the previous one, both read from
Order. A refusal by Order keeps the suggestion `shown`; only an explicit decline closes it as
declined. Replays do nothing twice: Order replays the same `Idempotency-Key`, and the status
check (`shown` to `accepted` or `declined`, one winner) emits each event once.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

from conversation_service.application.ports import InboundMessage, OrderRejected
from conversation_service.domain.chat import PlacedOrder, clarification_reply, idempotency_key
from conversation_service.domain.suggestions import (
    ACCEPT_ACTION_ID,
    ACCEPT_LABEL,
    DECLINE_ACTION_ID,
    DECLINE_LABEL,
    DECLINED_REPLY,
    SUGGESTION_NOT_VALID_REPLY,
    Candidate,
    MenuProduct,
    SuggestionStatus,
    SuggestionType,
    accepted_reply,
    select_suggestions,
    suggestion_sentence,
)
from platform_lib.envelope import EventEnvelope

PRODUCER = "conversation-service"

QUICK_REPLIES: tuple[tuple[str, str], ...] = (
    (ACCEPT_ACTION_ID, ACCEPT_LABEL),
    (DECLINE_ACTION_ID, DECLINE_LABEL),
)


class MenuReader(Protocol):
    """Read side of the menu projection (SAD 8.3); implemented by the projection task."""

    async def get_products(
        self, tenant_id: str, product_ids: Collection[str]
    ) -> Sequence[MenuProduct]:
        """Projection rows (name, availability, complements, active promotion) of these ids;
        unknown ids are omitted."""
        ...

    async def list_promoted(self, tenant_id: str) -> Sequence[MenuProduct]:
        """Items that currently have an active promotion."""
        ...


class OrderEditor(Protocol):
    """Order's `GET` and `PATCH /internal/orders/{id}` (order.yaml)."""

    async def get_order(self, *, tenant_id: str, order_id: str) -> PlacedOrder | OrderRejected:
        """Raises `OrderUnavailableError` on a technical failure."""
        ...

    async def add_item(
        self, *, tenant_id: str, order_id: str, product_id: str, qty: int, idempotency_key: str
    ) -> PlacedOrder | OrderRejected:
        """Raises `OrderUnavailableError` on a technical failure."""
        ...


@dataclass(frozen=True, slots=True)
class StoredSuggestion:
    suggestion_id: str
    session_id: str
    order_id: str
    product_id: str
    type: SuggestionType
    status: SuggestionStatus


@dataclass(frozen=True, slots=True)
class OrderSuggestionHistory:
    """What the engine must not repeat (SAD 9.4 step 2)."""

    declined_product_ids: frozenset[str]  # declined anywhere in the session
    suggested_product_ids: frozenset[str]  # shown for this order, whatever the outcome
    open_suggestion: StoredSuggestion | None  # a `shown` one of this order


class SuggestionStore(Protocol):
    """Every method filters by `tenant_id` (SAD 8.2); writes include the outbox row."""

    async def history(
        self, tenant_id: str, session_id: str, order_id: str
    ) -> OrderSuggestionHistory: ...

    async def save_shown(
        self, tenant_id: str, suggestion: StoredSuggestion, event: EventEnvelope
    ) -> None:
        """Insert as `shown` and stage `SuggestionShown` in one transaction."""
        ...

    async def get(self, tenant_id: str, suggestion_id: str) -> StoredSuggestion | None: ...

    async def resolve(
        self,
        tenant_id: str,
        suggestion_id: str,
        status: SuggestionStatus,
        event: EventEnvelope,
    ) -> bool:
        """Move `shown` to `accepted` or `declined` and stage the event in one transaction;
        False (and no event) when the suggestion is no longer `shown`."""
        ...


@dataclass(frozen=True, slots=True)
class SuggestionOffer:
    suggestion_id: str
    type: SuggestionType
    product_id: str
    sentence: str
    quick_replies: tuple[tuple[str, str], ...] = QUICK_REPLIES


@dataclass(frozen=True, slots=True)
class ActionResult:
    reply: str
    order: PlacedOrder | None = None


def _event(tenant_id: str, event_type: str, data: dict) -> EventEnvelope:
    return EventEnvelope.new(
        event_type=event_type, data=data, producer=PRODUCER, tenant_id=tenant_id
    )


class SuggestionService:
    def __init__(
        self,
        store: SuggestionStore,
        orders: OrderEditor,
        id_factory: Callable[[str], str],
        menu: MenuReader | None = None,
    ) -> None:
        self._store = store
        self._orders = orders
        self._new_id = id_factory
        self.menu = menu

    @property
    def enabled(self) -> bool:
        return self.menu is not None

    async def suggest_after_order(
        self, *, tenant_id: str, session_id: str, order: PlacedOrder
    ) -> SuggestionOffer | None:
        """At most one suggestion for the placed order; None when the rules offer none."""
        if self.menu is None:
            return None
        history = await self._store.history(tenant_id, session_id, order.order_id)
        if history.open_suggestion is not None:
            # A resent message gets the same offer again, not a second suggestion.
            return await self._offer_for(tenant_id, history.open_suggestion)

        ordered = await self.menu.get_products(tenant_id, [i.product_id for i in order.items])
        promoted = await self.menu.list_promoted(tenant_id)
        complement_ids = {link.product_id for item in ordered for link in item.complements}
        complements = await self.menu.get_products(tenant_id, complement_ids)
        chosen = select_suggestions(
            ordered,
            [*complements, *promoted],
            declined_ids=history.declined_product_ids,
            suggested_ids=history.suggested_product_ids,
        )
        if not chosen:
            return None
        candidate = chosen[0]
        suggestion = StoredSuggestion(
            suggestion_id=self._new_id("sg"),
            session_id=session_id,
            order_id=order.order_id,
            product_id=candidate.product.product_id,
            type=candidate.type,
            status=SuggestionStatus.SHOWN,
        )
        event = _event(
            tenant_id,
            "SuggestionShown",
            {
                "suggestion_id": suggestion.suggestion_id,
                "order_id": suggestion.order_id,
                "type": suggestion.type.value,
                "product_id": suggestion.product_id,
            },
        )
        await self._store.save_shown(tenant_id, suggestion, event)
        return SuggestionOffer(
            suggestion_id=suggestion.suggestion_id,
            type=suggestion.type,
            product_id=suggestion.product_id,
            sentence=suggestion_sentence(candidate),
        )

    async def _offer_for(self, tenant_id: str, suggestion: StoredSuggestion) -> SuggestionOffer:
        assert self.menu is not None
        rows = await self.menu.get_products(tenant_id, [suggestion.product_id])
        if not rows:
            raise LookupError("product of a shown suggestion left the menu")
        sentence = suggestion_sentence(Candidate(product=rows[0], priority=None))
        return SuggestionOffer(
            suggestion_id=suggestion.suggestion_id,
            type=suggestion.type,
            product_id=suggestion.product_id,
            sentence=sentence,
        )

    async def handle_action(self, message: InboundMessage, session_id: str) -> ActionResult | None:
        """Run `accept_suggestion` or `decline_suggestion`; None for any other action id.

        `OrderUnavailableError` propagates (503 `upstream-unavailable`).
        """
        if message.action_id not in (ACCEPT_ACTION_ID, DECLINE_ACTION_ID):
            return None
        suggestion = None
        if message.suggestion_id:
            suggestion = await self._store.get(message.tenant_id, message.suggestion_id)
        if (
            suggestion is None
            or suggestion.session_id != session_id
            or suggestion.status is not SuggestionStatus.SHOWN
        ):
            return ActionResult(reply=SUGGESTION_NOT_VALID_REPLY)
        if message.action_id == DECLINE_ACTION_ID:
            return await self._decline(message.tenant_id, suggestion)
        return await self._accept(message, suggestion)

    async def _decline(self, tenant_id: str, suggestion: StoredSuggestion) -> ActionResult:
        event = _event(
            tenant_id,
            "SuggestionDeclined",
            {"suggestion_id": suggestion.suggestion_id, "order_id": suggestion.order_id},
        )
        await self._store.resolve(
            tenant_id, suggestion.suggestion_id, SuggestionStatus.DECLINED, event
        )
        return ActionResult(reply=DECLINED_REPLY)

    async def _accept(self, message: InboundMessage, suggestion: StoredSuggestion) -> ActionResult:
        tenant_id = message.tenant_id
        before = await self._orders.get_order(tenant_id=tenant_id, order_id=suggestion.order_id)
        if isinstance(before, OrderRejected):
            return ActionResult(reply=clarification_reply(before.reason))
        after = await self._orders.add_item(
            tenant_id=tenant_id,
            order_id=suggestion.order_id,
            product_id=suggestion.product_id,
            qty=1,
            idempotency_key=idempotency_key(
                message.channel,
                message.external_user_id,
                message.message_id,
                action=ACCEPT_ACTION_ID,
            ),
        )
        if isinstance(after, OrderRejected):
            return ActionResult(reply=clarification_reply(after.reason))
        event = _event(
            tenant_id,
            "SuggestionAccepted",
            {
                "suggestion_id": suggestion.suggestion_id,
                "order_id": suggestion.order_id,
                "added_amount": after.total - before.total,
            },
        )
        await self._store.resolve(
            tenant_id, suggestion.suggestion_id, SuggestionStatus.ACCEPTED, event
        )
        name = next(
            (i.name for i in after.items if i.product_id == suggestion.product_id),
            suggestion.product_id,
        )
        return ActionResult(reply=accepted_reply(name, after.total), order=after)

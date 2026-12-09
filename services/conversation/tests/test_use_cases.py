"""The chat turn use case with in-memory fakes of its ports."""

import asyncio
from collections.abc import Sequence

import pytest

from conversation_service.application.ports import (
    InboundMessage,
    OrderRejected,
    OrderUnavailableError,
)
from conversation_service.application.use_cases import handle_message
from conversation_service.domain.chat import (
    ACTION_NOT_AVAILABLE_REPLY,
    OrderLine,
    PlacedItem,
    PlacedOrder,
    RejectionReason,
    clarification_reply,
)

ORDER = PlacedOrder(
    order_id="ord_501",
    status="CREATED",
    items=(PlacedItem("p_12", "همبرگر مرغ", 2, 185000),),
    total=370000,
    currency="IRT",
)


class MemoryStore:
    def __init__(self) -> None:
        self.inbound: list[InboundMessage] = []
        self.replies: list[dict] = []

    async def record_inbound(self, message: InboundMessage) -> str:
        self.inbound.append(message)
        return "s_1"

    async def record_reply(self, **kwargs: object) -> None:
        self.replies.append(kwargs)


class StubOrders:
    def __init__(self, outcome: PlacedOrder | OrderRejected | Exception) -> None:
        self.outcome = outcome
        self.calls: list[dict] = []

    async def create_order(
        self, *, tenant_id: str, customer_ref: str, lines: Sequence[OrderLine], idempotency_key: str
    ) -> PlacedOrder | OrderRejected:
        self.calls.append(
            {
                "tenant_id": tenant_id,
                "customer_ref": customer_ref,
                "lines": tuple(lines),
                "idempotency_key": idempotency_key,
            }
        )
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


TEXT = InboundMessage(
    tenant_id="rest_42", channel="bale", external_user_id="981", message_id="m-1", text="سلام"
)
ACTION = InboundMessage(
    tenant_id="rest_42",
    channel="bale",
    external_user_id="981",
    message_id="m-2",
    action_id="accept_suggestion",
    suggestion_id="sg_77",
)


def test_text_places_fake_order_with_key() -> None:
    store, orders = MemoryStore(), StubOrders(ORDER)
    result = asyncio.run(handle_message(TEXT, store, orders))
    assert result.order == ORDER
    assert result.session_id == "s_1"
    assert orders.calls == [
        {
            "tenant_id": "rest_42",
            "customer_ref": "bale:981",
            "lines": (OrderLine("p_12", 2), OrderLine("p_31", 1)),
            "idempotency_key": "bale:981:m-1",
        }
    ]
    assert store.replies == [
        {
            "tenant_id": "rest_42",
            "session_id": "s_1",
            "reply_to": "m-1",
            "text": result.reply,
            "order_id": "ord_501",
        }
    ]


def test_rejection_becomes_clarification() -> None:
    store = MemoryStore()
    orders = StubOrders(OrderRejected(RejectionReason.ITEM_UNAVAILABLE))
    result = asyncio.run(handle_message(TEXT, store, orders))
    assert result.order is None
    assert result.reply == clarification_reply(RejectionReason.ITEM_UNAVAILABLE)
    assert store.replies[0]["order_id"] is None


def test_action_does_not_call_order() -> None:
    store, orders = MemoryStore(), StubOrders(ORDER)
    result = asyncio.run(handle_message(ACTION, store, orders))
    assert result.reply == ACTION_NOT_AVAILABLE_REPLY
    assert result.order is None
    assert orders.calls == []
    assert store.inbound == [ACTION]


def test_order_unavailable_propagates_without_reply() -> None:
    store, orders = MemoryStore(), StubOrders(OrderUnavailableError("down"))
    with pytest.raises(OrderUnavailableError):
        asyncio.run(handle_message(TEXT, store, orders))
    assert store.inbound == [TEXT]
    assert store.replies == []

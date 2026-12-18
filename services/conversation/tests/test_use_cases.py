"""The chat turn use case and pipeline with in-memory fakes of their ports."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace

import pytest

from conversation_service.application.extraction import RuleBasedExtractor
from conversation_service.application.pipeline import ChatPipeline
from conversation_service.application.ports import (
    InboundMessage,
    OrderRejected,
    OrderUnavailableError,
)
from conversation_service.application.retrieval import Candidate
from conversation_service.application.use_cases import handle_message
from conversation_service.domain.chat import (
    ACTION_NOT_AVAILABLE_REPLY,
    OrderLine,
    PlacedItem,
    PlacedOrder,
    RejectionReason,
    clarification_reply,
)
from conversation_service.domain.extraction import Extraction, Intent
from conversation_service.domain.replies import (
    NO_ORDER_YET_REPLY,
    NOT_SUPPORTED_REPLY,
    OUT_OF_SCOPE_REPLY,
)

ORDER = PlacedOrder(
    order_id="ord_501",
    status="CREATED",
    items=(
        PlacedItem("p_12", "همبرگر مرغ", 2, 185000),
        PlacedItem("p_31", "نوشابه خانواده", 1, 40000),
    ),
    total=410000,
    currency="IRT",
)


def candidate(pid: str, name: str, aliases: tuple[str, ...], price: int, available: bool = True):
    return Candidate(pid, name, aliases, price, available, None, None, 1, "lexical")


MENU = [
    candidate("p_12", "همبرگر مرغ", ("همبر مرغ",), 185000),
    candidate("p_31", "نوشابه خانواده", ("نوشابه",), 40000),
    candidate("p_44", "سیب‌زمینی سرخ‌کرده", ("سیب زمینی",), 60000),
]


class MemoryStore:
    def __init__(self, latest: str | None = None) -> None:
        self.inbound: list[InboundMessage] = []
        self.replies: list[dict] = []
        self.latest = latest

    async def record_inbound(self, message: InboundMessage) -> str:
        self.inbound.append(message)
        return "s_1"

    async def record_reply(self, **kwargs: object) -> None:
        self.replies.append(kwargs)

    async def latest_order_id(self, tenant_id: str, session_id: str) -> str | None:
        return self.latest


class FakeRetriever:
    def __init__(self, candidates: Sequence[Candidate] = MENU) -> None:
        self.candidates = list(candidates)

    async def retrieve(self, tenant_id: str, text: str, *, top_k: int = 8) -> list[Candidate]:
        return self.candidates


class FakeExtractor:
    def __init__(self, extraction: Extraction) -> None:
        self.extraction = extraction

    async def extract(self, tenant_id: str, normalized_text: str, candidates: Sequence[Candidate]):
        return self.extraction


class StubOrders:
    def __init__(self, outcome: PlacedOrder | OrderRejected | Exception) -> None:
        self.outcome = outcome
        self.calls: list[dict] = []
        self.reads: list[str] = []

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

    async def get_order(self, *, tenant_id: str, order_id: str) -> PlacedOrder | OrderRejected:
        self.reads.append(order_id)
        assert not isinstance(self.outcome, Exception)
        return self.outcome


def message(text: str = "دو تا همبر مرغ با یه نوشابه خانواده") -> InboundMessage:
    return InboundMessage(
        tenant_id="rest_42", channel="bale", external_user_id="981", message_id="m-1", text=text
    )


ACTION = InboundMessage(
    tenant_id="rest_42",
    channel="bale",
    external_user_id="981",
    message_id="m-2",
    action_id="accept_suggestion",
    suggestion_id="sg_77",
)


def run(msg, orders, store=None, *, extractor=None, candidates=MENU):
    store = store or MemoryStore()
    pipeline = ChatPipeline(
        FakeRetriever(candidates), extractor or RuleBasedExtractor(), orders, store
    )
    return asyncio.run(handle_message(msg, store, pipeline)), store


def test_text_places_order_from_extraction_with_key() -> None:
    orders = StubOrders(ORDER)
    result, store = run(message(), orders)
    assert result.order == ORDER
    assert orders.calls == [
        {
            "tenant_id": "rest_42",
            "customer_ref": "bale:981",
            "lines": (OrderLine("p_12", 2), OrderLine("p_31", 1)),
            "idempotency_key": "bale:981:m-1",
        }
    ]
    assert "۴۱۰٬۰۰۰" in result.reply  # the total as Order returned it
    assert store.replies[0]["order_id"] == "ord_501"
    assert store.replies[0]["reply_to"] == "m-1"


def test_unmatched_part_is_named_after_the_confirmation() -> None:
    orders = StubOrders(ORDER)
    result, _ = run(message("دو تا قورمه سبزی با یه نوشابه خانواده"), orders)
    assert result.order == ORDER
    assert orders.calls[0]["lines"] == (OrderLine("p_31", 1),)
    assert result.reply.endswith("«قورمه سبزی» رو متوجه نشدم، لطفاً دوباره بگو.")


def test_rejection_becomes_clarification() -> None:
    orders = StubOrders(OrderRejected(RejectionReason.ITEM_UNAVAILABLE))
    result, store = run(message(), orders)
    assert result.order is None
    assert result.reply == clarification_reply(RejectionReason.ITEM_UNAVAILABLE)
    assert store.replies[0]["order_id"] is None


def test_candidate_unavailable_in_projection_skips_order() -> None:
    orders = StubOrders(ORDER)
    menu = [replace(MENU[0], is_available=False), MENU[1]]
    result, _ = run(message(), orders, candidates=menu)
    assert orders.calls == []
    assert result.order is None
    assert "همبرگر مرغ" in result.reply


def test_low_confidence_extraction_asks_instead_of_ordering() -> None:
    extraction = Extraction(Intent.ADD_ITEMS, (), ("پیتزا",), 0.9)
    orders = StubOrders(ORDER)
    result, _ = run(message("یه پیتزا"), orders, extractor=FakeExtractor(extraction))
    assert orders.calls == []
    assert "پیتزا" in result.reply


def test_price_question_answers_from_projection_without_order() -> None:
    orders = StubOrders(ORDER)
    result, _ = run(message("سیب زمینی چنده؟"), orders)
    assert orders.calls == []
    assert "۶۰٬۰۰۰" in result.reply
    assert "طبق منو" in result.reply


def test_out_of_scope_reply() -> None:
    result, _ = run(message("هوا چطوره؟"), StubOrders(ORDER))
    assert result.reply == OUT_OF_SCOPE_REPLY


def test_unsupported_intents_get_polite_reply() -> None:
    result, _ = run(message("کنسلش کن"), StubOrders(ORDER))
    assert result.reply == NOT_SUPPORTED_REPLY


def test_order_status_reads_latest_order_from_order() -> None:
    orders = StubOrders(ORDER)
    result, _ = run(message("سفارشم کجاست؟"), orders, MemoryStore(latest="ord_501"))
    assert orders.reads == ["ord_501"]
    assert "ord_501" in result.reply


def test_order_status_without_order() -> None:
    result, _ = run(message("سفارشم کجاست؟"), StubOrders(ORDER))
    assert result.reply == NO_ORDER_YET_REPLY


def test_action_does_not_call_order() -> None:
    orders = StubOrders(ORDER)
    result, store = run(ACTION, orders)
    assert result.reply == ACTION_NOT_AVAILABLE_REPLY
    assert result.order is None
    assert orders.calls == []
    assert store.inbound == [ACTION]


def test_order_unavailable_propagates_without_reply() -> None:
    store = MemoryStore()
    with pytest.raises(OrderUnavailableError):
        run(message(), StubOrders(OrderUnavailableError("down")), store)
    assert len(store.inbound) == 1
    assert store.replies == []

"""Use-case races and helpers: idempotency-key race, optimistic edit retry, cursor, hash."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from order_service.application.use_cases import (
    InvalidCursorError,
    OrderService,
    decode_cursor,
    encode_cursor,
    request_hash,
)
from order_service.domain.order import (
    ChangeOp,
    ItemChange,
    Order,
    Quote,
    QuotedProduct,
    RequestedItem,
)
from order_service.domain.status import OrderStatus
from order_service.infrastructure.models import IdempotencyKeyRow, OrderRow, Outbox
from order_service.infrastructure.unit_of_work import SqlUnitOfWork

MENU = {
    "p_12": QuotedProduct("p_12", "همبرگر مرغ", True, 185000),
    "p_31": QuotedProduct("p_31", "نوشابه خانواده", True, 40000),
    "p_44": QuotedProduct("p_44", "سیب‌زمینی سرخ‌کرده", True, 48000),
}
ITEMS = [RequestedItem("p_12", 2)]
BODY = {"customer_ref": "bale:1", "customer_id": None, "items": [{"product_id": "p_12", "qty": 2}]}


class Quoter:
    """Answers from MENU; runs `before` once on the first call to simulate a racing request."""

    def __init__(self, before=None) -> None:
        self.before = before
        self.calls = 0

    async def quote(self, tenant_id: str, items: Sequence[RequestedItem]) -> Quote:
        self.calls += 1
        if self.before is not None:
            before, self.before = self.before, None
            await before()
        return Quote({i.product_id: MENU[i.product_id] for i in items})


def service(sessions, quoter) -> OrderService:
    ids = iter(f"ord_{n}" for n in range(100))
    return OrderService(
        lambda: SqlUnitOfWork(sessions),
        quoter,
        producer="order-service",
        clock=lambda: datetime(2026, 11, 18, 10, tzinfo=UTC),
        new_id=lambda: next(ids),
    )


async def _create(svc: OrderService, key: str = "k"):
    return await svc.create_order(
        "rest_42", key, customer_ref="bale:1", customer_id=None, items=ITEMS, body=BODY
    )


def test_concurrent_create_with_same_key_replays_winner(sessions, rows) -> None:
    winner = service(sessions, Quoter())
    winner_ids = iter(["ord_winner"])
    winner._new_id = lambda: next(winner_ids)
    loser = service(sessions, Quoter(before=lambda: _create(winner)))

    result = asyncio.run(_create(loser))
    assert result.replayed and result.body["order_id"] == "ord_winner"
    assert [r.order_id for r in rows(OrderRow)] == ["ord_winner"]
    assert len(rows(Outbox)) == 1 and len(rows(IdempotencyKeyRow)) == 1


def test_edit_retries_after_a_concurrent_edit(sessions, rows) -> None:
    base = service(sessions, Quoter())
    order_id = asyncio.run(_create(base)).body["order_id"]

    async def racing_edit() -> None:
        await base.update_items(
            "rest_42",
            order_id,
            "k-race",
            changes=[ItemChange(ChangeOp.ADD, "p_31", 1)],
            body={"race": True},
        )

    quoter = Quoter(before=racing_edit)
    result = asyncio.run(
        service(sessions, quoter).update_items(
            "rest_42",
            order_id,
            "k-main",
            changes=[ItemChange(ChangeOp.ADD, "p_44", 1)],
            body={"main": True},
        )
    )
    assert [i["product_id"] for i in result.body["items"]] == ["p_12", "p_31", "p_44"]
    assert result.body["total"] == 2 * 185000 + 40000 + 48000
    assert quoter.calls == 2  # planned and quoted again on the fresh lines
    assert rows(OrderRow)[0].version == 3
    assert [e.event_type for e in rows(Outbox)].count("OrderUpdated") == 2


def test_unchanged_edit_stores_key_without_event(sessions, rows) -> None:
    svc = service(sessions, Quoter())
    order_id = asyncio.run(_create(svc)).body["order_id"]
    result = asyncio.run(
        svc.update_items(
            "rest_42",
            order_id,
            "k-same",
            changes=[ItemChange(ChangeOp.SET_QUANTITY, "p_12", 2)],
            body={"same": True},
        )
    )
    assert result.body["items"][0]["qty"] == 2
    assert [e.event_type for e in rows(Outbox)] == ["OrderCreated"]
    assert len(rows(IdempotencyKeyRow)) == 2


def test_request_hash_is_canonical() -> None:
    a = request_hash("create_order", None, {"x": 1, "y": [1, 2]})
    assert a == request_hash("create_order", None, {"y": [1, 2], "x": 1})
    assert a != request_hash("update_order_items", None, {"x": 1, "y": [1, 2]})
    assert a != request_hash("create_order", "ord_1", {"x": 1, "y": [1, 2]})


def test_cursor_round_trip() -> None:
    order = Order(
        "ord_1",
        OrderStatus.CREATED,
        (),
        "bale:1",
        None,
        datetime(2026, 11, 18, 10, 0, 0, 123456, tzinfo=UTC),
        datetime(2026, 11, 18, 10, tzinfo=UTC),
    )
    assert decode_cursor(encode_cursor(order)) == (order.created_at, "ord_1")


@pytest.mark.parametrize(
    "cursor",
    ["", "%%%", "eyJjIjoiMjAyNi0xMS0xOFQxMDowMDowMCIsIm8iOiJvcmRfMSJ9", "eyJjIjogMX0"],
)
def test_bad_cursor(cursor: str) -> None:
    # The third is a valid cursor shape with a naive time; the fourth lacks the order id.
    with pytest.raises(InvalidCursorError):
        decode_cursor(cursor)

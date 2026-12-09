"""Domain rules of the chat turn (SAD 9.6, 11.4; ADR-16)."""

import pytest

from conversation_service.domain.chat import (
    ACTION_NOT_AVAILABLE_REPLY,
    FAKE_ORDER_LINES,
    OrderLine,
    PlacedItem,
    PlacedOrder,
    RejectionReason,
    clarification_reply,
    customer_ref,
    idempotency_key,
    order_placed_reply,
    persian_number,
)


def _order(*items: PlacedItem, total: int) -> PlacedOrder:
    return PlacedOrder(order_id="ord_1", status="CREATED", items=items, total=total, currency="IRT")


def test_fake_order_is_two_burgers_and_one_soda() -> None:
    assert FAKE_ORDER_LINES == (OrderLine("p_12", 2), OrderLine("p_31", 1))


def test_customer_ref_and_idempotency_key_formats() -> None:
    assert customer_ref("bale", "98123456") == "bale:98123456"
    assert idempotency_key("bale", "98123456", "bale-msg-55120") == "bale:98123456:bale-msg-55120"


def test_idempotency_key_is_header_safe_and_stable() -> None:
    key = idempotency_key("bale", "کاربر 1", "m%1\ud800")
    assert key == "bale:%DA%A9%D8%A7%D8%B1%D8%A8%D8%B1%201:m%251%ED%A0%80"
    assert key.isascii() and key.isprintable()
    assert idempotency_key("bale", "کاربر 1", "m%1\ud800") == key


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, "۰"), (2, "۲"), (40000, "۴۰٬۰۰۰"), (410000, "۴۱۰٬۰۰۰"), (1234567, "۱٬۲۳۴٬۵۶۷")],
)
def test_persian_number(value: int, expected: str) -> None:
    assert persian_number(value) == expected


def test_reply_states_items_and_total_from_order() -> None:
    order = _order(
        PlacedItem("p_12", "همبرگر مرغ", 2, 185000),
        PlacedItem("p_31", "نوشابه خانواده", 1, 40000),
        total=410000,
    )
    assert order_placed_reply(order) == (
        "سفارشت ثبت شد: ۲ همبرگر مرغ و ۱ نوشابه خانواده. جمع کل: ۴۱۰٬۰۰۰ تومان."
    )


def test_reply_total_is_never_recomputed() -> None:
    # The total comes from Order as is, even if it differs from the line sum.
    order = _order(PlacedItem("p_12", "همبرگر مرغ", 1, 185000), total=999)
    assert order_placed_reply(order).endswith("جمع کل: ۹۹۹ تومان.")


def test_reply_joins_three_items() -> None:
    order = _order(
        PlacedItem("a", "الف", 1, 1),
        PlacedItem("b", "ب", 2, 1),
        PlacedItem("c", "ج", 3, 1),
        total=6,
    )
    assert "۱ الف، ۲ ب و ۳ ج" in order_placed_reply(order)


def test_every_rejection_has_a_persian_clarification() -> None:
    replies = {clarification_reply(reason) for reason in RejectionReason}
    assert len(replies) == len(RejectionReason)
    assert all(reply.strip() for reply in replies)
    assert ACTION_NOT_AVAILABLE_REPLY.strip()

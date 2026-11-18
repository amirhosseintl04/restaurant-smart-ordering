"""Domain rules: which recipient each order event notifies (FR-08, SAD 7.2)."""

import pytest

from notification_service.domain.notices import (
    HANDLED_EVENT_TYPES,
    InvalidOrderEventError,
    Notice,
    RecipientKind,
    plan_notice,
)


def test_handles_exactly_the_four_order_events() -> None:
    assert set(HANDLED_EVENT_TYPES) == {
        "OrderCreated",
        "OrderUpdated",
        "OrderStatusChanged",
        "OrderCancelled",
    }


@pytest.mark.parametrize("event_type", ["OrderCreated", "OrderUpdated"])
def test_new_and_changed_orders_alert_staff(event_type: str) -> None:
    assert plan_notice(event_type, {"order_id": "ord_501"}) == Notice(
        event_type, "ord_501", RecipientKind.STAFF
    )


@pytest.mark.parametrize("to", ["ACCEPTED", "PREPARING", "READY", "DELIVERED"])
def test_status_change_notifies_customer(to: str) -> None:
    notice = plan_notice("OrderStatusChanged", {"order_id": "ord_501", "to": to})
    assert notice.recipient is RecipientKind.CUSTOMER


@pytest.mark.parametrize(
    ("cancelled_by", "recipient"),
    [("customer", RecipientKind.STAFF), ("staff", RecipientKind.CUSTOMER)],
)
def test_cancellation_notifies_the_other_party(cancelled_by: str, recipient: RecipientKind) -> None:
    data = {"order_id": "ord_501", "cancelled_by": cancelled_by, "reason": None}
    assert plan_notice("OrderCancelled", data).recipient is recipient


@pytest.mark.parametrize(
    ("event_type", "data"),
    [
        ("OrderCreated", {}),
        ("OrderCreated", {"order_id": ""}),
        ("OrderCreated", {"order_id": 501}),
        ("OrderCreated", {"order_id": "x" * 65}),
        ("OrderStatusChanged", {"order_id": "ord_501"}),
        ("OrderStatusChanged", {"order_id": "ord_501", "to": "CANCELLED"}),
        ("OrderCancelled", {"order_id": "ord_501"}),
        ("OrderCancelled", {"order_id": "ord_501", "cancelled_by": "system"}),
        ("SuggestionShown", {"order_id": "ord_501"}),
    ],
)
def test_invalid_data_is_rejected(event_type: str, data: dict) -> None:
    with pytest.raises(InvalidOrderEventError):
        plan_notice(event_type, data)


def test_invalid_data_error_is_a_value_error() -> None:
    assert issubclass(InvalidOrderEventError, ValueError)

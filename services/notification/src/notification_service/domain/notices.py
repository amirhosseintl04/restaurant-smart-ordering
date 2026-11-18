"""Who is notified about which order event (SAD 7.2, FR-08). Pure Python, no I/O.

FR-08: staff are notified of new orders and customers of status changes. Per event:

| Event | Recipient |
| --- | --- |
| `OrderCreated` | staff (new-order alert, SAD 10.1) |
| `OrderUpdated` | staff (the items they prepare changed, SAD 10.2) |
| `OrderStatusChanged` | customer (status notice, SAD 10.5) |
| `OrderCancelled` | the other party: staff if the customer cancelled, else the customer |

Iteration 1 only records the delivery as `logged`; sending over Bale arrives in Iteration 3.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

ORDER_CREATED = "OrderCreated"
ORDER_UPDATED = "OrderUpdated"
ORDER_STATUS_CHANGED = "OrderStatusChanged"
ORDER_CANCELLED = "OrderCancelled"

MAX_ID_LENGTH = 64
CANCELLED_BY = ("customer", "staff")
STATUSES_TO = ("ACCEPTED", "PREPARING", "READY", "DELIVERED")


class RecipientKind(StrEnum):
    STAFF = "staff"
    CUSTOMER = "customer"


class DeliveryStatus(StrEnum):
    LOGGED = "logged"  # Iteration 1: written to the log instead of sent


class InvalidOrderEventError(ValueError):
    """The event's `data` lacks what Notification needs (the runner retries, then DLQ)."""


@dataclass(frozen=True)
class Notice:
    event_type: str
    order_id: str
    recipient: RecipientKind


def _order_id(data: Mapping[str, Any]) -> str:
    order_id = data.get("order_id")
    if not isinstance(order_id, str) or not 1 <= len(order_id) <= MAX_ID_LENGTH:
        raise InvalidOrderEventError("data.order_id must be a non-empty string")
    return order_id


def _created_or_updated(_: Mapping[str, Any]) -> RecipientKind:
    return RecipientKind.STAFF


def _status_changed(data: Mapping[str, Any]) -> RecipientKind:
    if data.get("to") not in STATUSES_TO:
        raise InvalidOrderEventError(f"data.to must be one of {', '.join(STATUSES_TO)}")
    return RecipientKind.CUSTOMER


def _cancelled(data: Mapping[str, Any]) -> RecipientKind:
    cancelled_by = data.get("cancelled_by")
    if cancelled_by not in CANCELLED_BY:
        raise InvalidOrderEventError("data.cancelled_by must be customer or staff")
    return RecipientKind.STAFF if cancelled_by == "customer" else RecipientKind.CUSTOMER


_RECIPIENT_RULES: dict[str, Callable[[Mapping[str, Any]], RecipientKind]] = {
    ORDER_CREATED: _created_or_updated,
    ORDER_UPDATED: _created_or_updated,
    ORDER_STATUS_CHANGED: _status_changed,
    ORDER_CANCELLED: _cancelled,
}

HANDLED_EVENT_TYPES = tuple(_RECIPIENT_RULES)


def plan_notice(event_type: str, data: Mapping[str, Any]) -> Notice:
    """The notice an order event calls for; raises `InvalidOrderEventError` on bad data."""
    rule = _RECIPIENT_RULES.get(event_type)
    if rule is None:
        raise InvalidOrderEventError(f"Notification does not handle {event_type}")
    return Notice(event_type=event_type, order_id=_order_id(data), recipient=rule(data))

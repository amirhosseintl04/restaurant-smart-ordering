"""Aggregation rules of the Analytics service (SAD 4.2, 8.1).

Analytics keeps aggregated report data only, built from events; no personal data (customer
references, names, phone numbers) is stored. Every consumed event increments one counter per
tenant, UTC day and event type; `OrderCreated` also adds one order and its `total` to the
tenant's daily sales.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

ORDER_CREATED = "OrderCreated"

# Event types routed to `analytics.q` (SAD 7.2, 7.3; `contracts/events/registry.json`).
COUNTED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "OrderCreated",
        "OrderUpdated",
        "OrderStatusChanged",
        "OrderCancelled",
        "SuggestionShown",
        "SuggestionAccepted",
        "SuggestionDeclined",
        "CustomerRegistered",
    }
)


class InvalidEventDataError(ValueError):
    """The event payload lacks a value the aggregation needs."""


def report_day(occurred_at: datetime) -> date:
    """The report day of an event: the UTC calendar date of `occurred_at`."""
    if occurred_at.utcoffset() is None:
        raise InvalidEventDataError("occurred_at must be timezone-aware")
    return occurred_at.astimezone(UTC).date()


@dataclass(frozen=True)
class SaleRecord:
    """One placed order's contribution to `daily_sales`."""

    orders: int
    revenue: int


def sale_from_order_created(data: dict[str, Any]) -> SaleRecord:
    """The sale of an `OrderCreated` payload: one order and its `total` (money, SAD 11.1)."""
    total = data.get("total")
    # bool is an int subclass; a JSON `true` is not an amount.
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise InvalidEventDataError("OrderCreated.total must be a non-negative integer")
    return SaleRecord(orders=1, revenue=total)

"""JSON forms of an order: the `Order` response of `order.yaml` and the `order.*` event data.

The response form is also what `idempotency_keys.response_body` stores, so a replay returns
exactly the first answer (SAD 6.3, ADR-16).
"""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from order_service.domain.order import Order, OrderLine

CURRENCY = "IRT"
ORDER_SOURCE = "conversation"


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def order_json(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "status": order.status.value,
        "items": [
            {
                "product_id": line.product_id,
                "name": line.name,
                "qty": line.qty,
                "unit_price": line.unit_price,
            }
            for line in order.lines
        ],
        "total": order.total,
        "currency": CURRENCY,
        "customer_ref": order.customer_ref,
        "customer_id": order.customer_id,
        "created_at": iso(order.created_at),
        "updated_at": iso(order.updated_at),
    }


def _event_lines(lines: Iterable[OrderLine]) -> list[dict[str, Any]]:
    """`order_line` of `common.schema.json`; Order always sends the snapshotted name."""
    return [
        {
            "product_id": line.product_id,
            "qty": line.qty,
            "unit_price": line.unit_price,
            "name": line.name,
        }
        for line in lines
    ]


def order_created_data(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "customer_ref": order.customer_ref,
        "items": _event_lines(order.lines),
        "total": order.total,
        "source": ORDER_SOURCE,
    }


def order_updated_data(
    order: Order, added: Iterable[OrderLine], removed: Iterable[OrderLine]
) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "customer_ref": order.customer_ref,
        "added_items": _event_lines(added),
        "removed_items": _event_lines(removed),
        "total": order.total,
    }

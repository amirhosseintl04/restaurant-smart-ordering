"""Order API behaviour against `order.yaml`, SAD 6.3, 6.4, 10.1, 10.2, 10.5 and ADR-16."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from order_service.infrastructure.models import (
    IdempotencyKeyRow,
    OrderItemRow,
    OrderRow,
    OrderStatusHistoryRow,
    Outbox,
)

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
ORDERS = "/internal/orders"
H = {"X-Tenant-Id": "rest_42", "X-Correlation-Id": "c-test-1"}
BODY = {
    "customer_ref": "bale:98123456",
    "items": [{"product_id": "p_12", "qty": 2}, {"product_id": "p_31", "qty": 1}],
}
PROBLEM = "https://api.example.com/problems/"


def _registry() -> Registry:
    resources = []
    for path in EVENTS_DIR.glob("*.schema.json"):
        resource = Resource.from_contents(json.loads(path.read_text("utf-8")))
        resources.append((path.name, resource))
    return Registry().with_resources(resources)


REGISTRY = _registry()


def assert_event_valid(payload: dict[str, Any]) -> None:
    schema = json.loads((EVENTS_DIR / f"{payload['event_type']}.schema.json").read_text("utf-8"))
    validator = Draft202012Validator(schema, registry=REGISTRY, format_checker=FormatChecker())
    errors = [error.message for error in validator.iter_errors(payload)]
    assert errors == []


def create(client: TestClient, key: str = "bale:98123456:m1", body=BODY, headers=H):
    return client.post(ORDERS, json=body, headers={**headers, "Idempotency-Key": key})


def patch(client: TestClient, order_id: str, changes: list, key: str, headers=H):
    return client.patch(
        f"{ORDERS}/{order_id}/items",
        json={"changes": changes},
        headers={**headers, "Idempotency-Key": key},
    )


def problem(response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["type"] == PROBLEM + slug
    assert body["correlation_id"] == response.headers["X-Correlation-Id"]
    return body


def set_status(sessions: async_sessionmaker, order_id: str, status: str) -> None:
    async def main() -> None:
        async with sessions() as session, session.begin():
            await session.execute(
                update(OrderRow).where(OrderRow.order_id == order_id).values(status=status)
            )

    asyncio.run(main())


# Create -----------------------------------------------------------------------------------


def test_create_snapshots_prices_and_writes_outbox(client: TestClient, rows, catalog) -> None:
    response = create(client)
    assert response.status_code == 201
    order = response.json()
    assert order["status"] == "CREATED" and order["total"] == 410000
    assert order["currency"] == "IRT" and order["customer_id"] is None
    assert order["items"] == [
        {"product_id": "p_12", "name": "همبرگر مرغ", "qty": 2, "unit_price": 185000},
        {"product_id": "p_31", "name": "نوشابه خانواده", "qty": 1, "unit_price": 40000},
    ]
    assert order["created_at"] == order["updated_at"] == "2026-11-18T10:00:00Z"

    items = rows(OrderItemRow)
    assert {(i.product_id, i.unit_price, i.name, i.tenant_id) for i in items} == {
        ("p_12", 185000, "همبرگر مرغ", "rest_42"),
        ("p_31", 40000, "نوشابه خانواده", "rest_42"),
    }
    [history] = rows(OrderStatusHistoryRow)
    assert (history.from_status, history.to_status) == (None, "CREATED")

    [event] = rows(Outbox)
    assert (event.event_type, event.routing_key, event.tenant_id) == (
        "OrderCreated",
        "order.created",
        "rest_42",
    )
    assert event.correlation_id == "c-test-1" and event.published_at is None
    assert_event_valid(event.payload)
    assert event.payload["data"]["total"] == 410000
    assert event.payload["data"]["items"][0]["name"] == "همبرگر مرغ"

    [request] = catalog.requests
    assert request.headers["X-Tenant-Id"] == "rest_42"
    assert request.headers["X-Correlation-Id"] == "c-test-1"
    assert catalog.payloads()[0] == {"items": BODY["items"]}


def test_price_comes_from_catalog_not_request(client: TestClient, catalog) -> None:
    catalog.menu["rest_42"]["p_12"]["unit_price"] = 150000
    body = {**BODY, "items": [{"product_id": "p_12", "qty": 1}]}
    assert create(client, body=body).json()["items"][0]["unit_price"] == 150000
    tampered = {**body, "items": [{"product_id": "p_12", "qty": 1, "unit_price": 1}]}
    problem(create(client, "k2", body=tampered), 422, "validation-error")


def test_replay_returns_first_order_and_publishes_nothing(client: TestClient, rows) -> None:
    first = create(client)
    second = create(client)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(rows(OrderRow)) == 1 and len(rows(Outbox)) == 1


def test_replay_ignores_explicit_null_customer_id(client: TestClient) -> None:
    first = create(client)
    second = create(client, body={**BODY, "customer_id": None})
    assert second.status_code == 200 and second.json() == first.json()


def test_key_reused_with_other_body(client: TestClient, rows) -> None:
    create(client)
    other = {**BODY, "items": [{"product_id": "p_12", "qty": 3}]}
    problem(create(client, body=other), 422, "idempotency-key-reused")
    assert len(rows(OrderRow)) == 1


def test_key_is_scoped_per_tenant(client: TestClient, rows) -> None:
    create(client)
    other = create(
        client,
        headers={"X-Tenant-Id": "rest_99"},
        body={**BODY, "items": [{"product_id": "p_12", "qty": 1}]},
    )
    assert other.status_code == 201
    assert other.json()["items"][0]["unit_price"] == 999000
    assert len(rows(IdempotencyKeyRow)) == 2


def test_unknown_item(client: TestClient, rows) -> None:
    body = {**BODY, "items": [{"product_id": "p_999", "qty": 1}, {"product_id": "p_12", "qty": 1}]}
    assert problem(create(client, body=body), 422, "unknown-item")["unknown_items"] == ["p_999"]
    assert rows(OrderRow) == [] and rows(Outbox) == [] and rows(IdempotencyKeyRow) == []


def test_item_unavailable(client: TestClient, rows) -> None:
    body = {**BODY, "items": [{"product_id": "p_50", "qty": 1}]}
    assert problem(create(client, body=body), 409, "item-unavailable")["unavailable_items"] == [
        "p_50"
    ]
    assert rows(OrderRow) == [] and rows(IdempotencyKeyRow) == []


@pytest.mark.parametrize("mode", ["slow", "down", "error", "garbage"])
def test_catalog_failure_is_503_and_stores_nothing(client, catalog, rows, mode: str) -> None:
    catalog.mode = mode
    problem(create(client), 503, "upstream-unavailable")
    assert rows(OrderRow) == [] and rows(Outbox) == [] and rows(IdempotencyKeyRow) == []
    catalog.mode = "ok"
    assert create(client).status_code == 201  # the same key may be retried


def test_duplicate_product_is_validation_error(client: TestClient, catalog) -> None:
    body = {**BODY, "items": [{"product_id": "p_12", "qty": 1}, {"product_id": "p_12", "qty": 2}]}
    errors = problem(create(client, body=body), 422, "validation-error")["errors"]
    assert errors == [{"pointer": "body.items.1.product_id", "detail": "Duplicate product_id"}]
    assert catalog.requests == []


def test_missing_idempotency_key(client: TestClient) -> None:
    problem(client.post(ORDERS, json=BODY, headers=H), 422, "validation-error")


def test_tenant_required(client: TestClient) -> None:
    response = client.post(ORDERS, json=BODY, headers={"Idempotency-Key": "k"})
    problem(response, 400, "tenant-required")


# Edit -------------------------------------------------------------------------------------


def test_add_new_product_quotes_it_and_publishes_deltas(client, catalog, rows) -> None:
    order = create(client).json()
    catalog.requests.clear()
    response = patch(
        client, order["order_id"], [{"op": "add", "product_id": "p_44", "qty": 1}], "k-e1"
    )
    assert response.status_code == 200
    edited = response.json()
    assert edited["total"] == 458000
    assert edited["items"][-1] == {
        "product_id": "p_44",
        "name": "سیب‌زمینی سرخ‌کرده",
        "qty": 1,
        "unit_price": 48000,
    }
    assert edited["created_at"] == order["created_at"] != edited["updated_at"]
    assert catalog.payloads() == [{"items": [{"product_id": "p_44", "qty": 1}]}]

    updated = [e for e in rows(Outbox) if e.event_type == "OrderUpdated"]
    assert len(updated) == 1
    assert_event_valid(updated[0].payload)
    data = updated[0].payload["data"]
    assert data["removed_items"] == [] and data["total"] == 458000
    assert data["added_items"] == [
        {"product_id": "p_44", "qty": 1, "unit_price": 48000, "name": "سیب‌زمینی سرخ‌کرده"}
    ]


def test_increase_keeps_snapshot_price(client, catalog, rows) -> None:
    order = create(client).json()
    catalog.menu["rest_42"]["p_12"]["unit_price"] = 1
    changes = [
        {"op": "set_quantity", "product_id": "p_12", "qty": 3},
        {"op": "remove", "product_id": "p_31"},
    ]
    edited = patch(client, order["order_id"], changes, "k-e2").json()
    assert edited["items"] == [
        {"product_id": "p_12", "name": "همبرگر مرغ", "qty": 3, "unit_price": 185000}
    ]
    assert edited["total"] == 555000
    data = [e for e in rows(Outbox) if e.event_type == "OrderUpdated"][0].payload["data"]
    added = sum(i["qty"] * i["unit_price"] for i in data["added_items"])
    removed = sum(i["qty"] * i["unit_price"] for i in data["removed_items"])
    assert added - removed == edited["total"] - order["total"]


def test_increase_of_unavailable_line(client, catalog, rows) -> None:
    order = create(client).json()
    catalog.menu["rest_42"]["p_12"]["is_available"] = False
    response = patch(
        client, order["order_id"], [{"op": "add", "product_id": "p_12", "qty": 1}], "k-e3"
    )
    assert problem(response, 409, "item-unavailable")["unavailable_items"] == ["p_12"]
    assert len(rows(Outbox)) == 1


def test_decrease_needs_no_quote(client, catalog) -> None:
    order = create(client).json()
    catalog.requests.clear()
    catalog.mode = "down"
    response = patch(
        client, order["order_id"], [{"op": "set_quantity", "product_id": "p_12", "qty": 1}], "k-e4"
    )
    assert response.status_code == 200 and response.json()["total"] == 225000
    assert catalog.requests == []


def test_edit_is_idempotent(client, rows) -> None:
    order_id = create(client).json()["order_id"]
    changes = [{"op": "add", "product_id": "p_31", "qty": 1}]
    first = patch(client, order_id, changes, "k-e5")
    second = patch(client, order_id, changes, "k-e5")
    assert second.status_code == 200 and second.json() == first.json()
    assert first.json()["items"][1]["qty"] == 2
    assert len([e for e in rows(Outbox) if e.event_type == "OrderUpdated"]) == 1
    other = patch(client, order_id, [{"op": "add", "product_id": "p_31", "qty": 2}], "k-e5")
    problem(other, 422, "idempotency-key-reused")
    # A create key may not be reused for an edit either.
    problem(patch(client, order_id, changes, "bale:98123456:m1"), 422, "idempotency-key-reused")


def test_unknown_and_missing_and_empty(client) -> None:
    order_id = create(client).json()["order_id"]
    unknown = patch(client, order_id, [{"op": "add", "product_id": "p_999", "qty": 1}], "a")
    assert problem(unknown, 422, "unknown-item")["unknown_items"] == ["p_999"]
    missing = patch(client, order_id, [{"op": "remove", "product_id": "p_44"}], "b")
    assert problem(missing, 422, "item-not-in-order")["missing_items"] == ["p_44"]
    empty = [{"op": "remove", "product_id": "p_12"}, {"op": "remove", "product_id": "p_31"}]
    problem(patch(client, order_id, empty, "c"), 422, "empty-order")


@pytest.mark.parametrize("status", ["ACCEPTED", "PREPARING", "READY", "DELIVERED", "CANCELLED"])
def test_only_created_orders_are_editable(client, sessions, catalog, status: str) -> None:
    order_id = create(client).json()["order_id"]
    set_status(sessions, order_id, status)
    catalog.requests.clear()
    response = patch(client, order_id, [{"op": "add", "product_id": "p_44", "qty": 1}], "k-ne")
    assert problem(response, 409, "order-not-editable")["order_status"] == status
    assert catalog.requests == []


def test_edit_catalog_down(client, catalog, rows) -> None:
    order_id = create(client).json()["order_id"]
    catalog.mode = "slow"
    response = patch(client, order_id, [{"op": "add", "product_id": "p_44", "qty": 1}], "k-up")
    problem(response, 503, "upstream-unavailable")
    assert len(rows(Outbox)) == 1 and len(rows(IdempotencyKeyRow)) == 1


def test_edit_unknown_order(client) -> None:
    response = patch(client, "ord_missing", [{"op": "remove", "product_id": "p_1"}], "k")
    problem(response, 404, "not-found")


# Reads and tenant isolation --------------------------------------------------------------


def test_get_order_and_tenant_isolation(client) -> None:
    order = create(client).json()
    assert client.get(f"{ORDERS}/{order['order_id']}", headers=H).json() == order
    other = {"X-Tenant-Id": "rest_99"}
    problem(client.get(f"{ORDERS}/{order['order_id']}", headers=other), 404, "not-found")
    response = patch(
        client, order["order_id"], [{"op": "remove", "product_id": "p_31"}], "x", headers=other
    )
    problem(response, 404, "not-found")
    assert client.get("/v1/orders", headers=other).json() == {"items": [], "next_cursor": None}


def test_list_oldest_first_with_filter_and_cursor(client, sessions) -> None:
    ids = [create(client, key=f"k{i}").json()["order_id"] for i in range(5)]
    set_status(sessions, ids[1], "ACCEPTED")

    page1 = client.get("/v1/orders", params={"limit": 2}, headers=H).json()
    assert [o["order_id"] for o in page1["items"]] == ids[:2]
    page2 = client.get(
        "/v1/orders", params={"limit": 2, "cursor": page1["next_cursor"]}, headers=H
    ).json()
    assert [o["order_id"] for o in page2["items"]] == ids[2:4]
    page3 = client.get(
        "/v1/orders", params={"limit": 2, "cursor": page2["next_cursor"]}, headers=H
    ).json()
    assert [o["order_id"] for o in page3["items"]] == ids[4:] and page3["next_cursor"] is None

    created = client.get("/v1/orders", params={"status": "CREATED"}, headers=H).json()
    assert [o["order_id"] for o in created["items"]] == [ids[0], *ids[2:]]
    accepted = client.get("/v1/orders", params={"status": "ACCEPTED"}, headers=H).json()
    assert [o["order_id"] for o in accepted["items"]] == [ids[1]]


@pytest.mark.parametrize("cursor", ["!!", "e30", "bm90LWpzb24"])
def test_invalid_cursor(client, cursor: str) -> None:
    body = problem(
        client.get("/v1/orders", params={"cursor": cursor}, headers=H), 422, "validation-error"
    )
    assert body["errors"][0]["pointer"] == "query.cursor"


def test_invalid_status_filter(client) -> None:
    problem(client.get("/v1/orders", params={"status": "LOST"}, headers=H), 422, "validation-error")


# Suspended restaurant ---------------------------------------------------------------------


def test_suspended_restaurant_cannot_order_or_edit(
    client, sessions, restaurant_event, rows, catalog
) -> None:
    from order_service.application.handlers import build_handlers
    from order_service.infrastructure.models import ProcessedEvent
    from order_service.infrastructure.repository import SqlTenantStatusStore
    from platform_lib.outbox import process_once

    order_id = create(client).json()["order_id"]
    handlers = build_handlers(SqlTenantStatusStore)
    event = restaurant_event("RestaurantSuspended", reason="unpaid")
    assert asyncio.run(process_once(sessions, ProcessedEvent, event, handlers[event.event_type]))

    catalog.requests.clear()
    body = problem(create(client, key="k-s"), 403, "restaurant-suspended")
    assert body["detail"] == "Restaurant rest_42 is suspended."
    response = patch(client, order_id, [{"op": "add", "product_id": "p_44", "qty": 1}], "k-s2")
    problem(response, 403, "restaurant-suspended")
    assert catalog.requests == []
    # A replay of a request answered before the suspension still returns its first result.
    assert create(client).status_code == 200
    # Reads keep working, and another tenant is unaffected.
    assert client.get(f"{ORDERS}/{order_id}", headers=H).status_code == 200
    other = create(
        client,
        key="k-o",
        headers={"X-Tenant-Id": "rest_99"},
        body={**BODY, "items": [{"product_id": "p_12", "qty": 1}]},
    )
    assert other.status_code == 201


def test_correlation_id_echoed(client: TestClient) -> None:
    assert create(client).headers["X-Correlation-Id"] == "c-test-1"


def test_rows_carry_tenant(client: TestClient, rows: Callable) -> None:
    create(client)
    for model in (OrderRow, OrderItemRow, OrderStatusHistoryRow, IdempotencyKeyRow, Outbox):
        assert {row.tenant_id for row in rows(model)} == {"rest_42"}

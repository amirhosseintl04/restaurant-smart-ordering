"""Review acceptance tests for I1-10 (SAD 6.3, 6.4, 10.2; ADR-16 idempotency and edit pricing)."""

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from order_service.infrastructure.models import IdempotencyKeyRow, OrderRow, Outbox

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
ORDERS = "/internal/orders"
H = {"X-Tenant-Id": "rest_42", "X-Correlation-Id": "c-review-1"}
BODY = {
    "customer_ref": "bale:98123456",
    "items": [{"product_id": "p_12", "qty": 2}, {"product_id": "p_31", "qty": 1}],
}


def _validator(event_type: str) -> Draft202012Validator:
    registry = Registry().with_resources(
        (path.name, Resource.from_contents(json.loads(path.read_text("utf-8"))))
        for path in EVENTS_DIR.glob("*.schema.json")
    )
    schema = json.loads((EVENTS_DIR / f"{event_type}.schema.json").read_text("utf-8"))
    return Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())


def _subtotal(lines: list[dict[str, Any]]) -> int:
    return sum(line["qty"] * line["unit_price"] for line in lines)


def test_create_key_reused_on_edit_is_rejected_and_changes_nothing(client: TestClient, rows):
    created = client.post(ORDERS, json=BODY, headers={**H, "Idempotency-Key": "bale:1:m1"})
    assert created.status_code == 201
    order_id = created.json()["order_id"]

    response = client.patch(
        f"{ORDERS}/{order_id}/items",
        json={"changes": [{"op": "add", "product_id": "p_44", "qty": 1}]},
        headers={**H, "Idempotency-Key": "bale:1:m1"},
    )

    assert response.status_code == 422
    assert response.json()["type"].endswith("/idempotency-key-reused")
    assert [row.total for row in rows(OrderRow)] == [410000]
    assert [row.event_type for row in rows(Outbox)] == ["OrderCreated"]
    assert len(rows(IdempotencyKeyRow)) == 1


def test_mixed_edit_deltas_add_up_to_total_change(client: TestClient, catalog, rows):
    created = client.post(ORDERS, json=BODY, headers={**H, "Idempotency-Key": "bale:1:m1"})
    before = created.json()
    # Catalog raises p_12 after placement: the existing line must keep 185000 (ADR-16).
    catalog.menu["rest_42"]["p_12"]["unit_price"] = 999000

    response = client.patch(
        f"{ORDERS}/{before['order_id']}/items",
        json={
            "changes": [
                {"op": "add", "product_id": "p_12", "qty": 1},
                {"op": "remove", "product_id": "p_31"},
                {"op": "add", "product_id": "p_44", "qty": 2},
                {"op": "set_quantity", "product_id": "p_44", "qty": 1},
            ]
        },
        headers={**H, "Idempotency-Key": "bale:1:m2"},
    )

    assert response.status_code == 200, response.text
    after = response.json()
    assert {i["product_id"]: i["unit_price"] for i in after["items"]} == {
        "p_12": 185000,
        "p_44": 48000,
    }
    [event] = [row.payload for row in rows(Outbox) if row.event_type == "OrderUpdated"]
    assert list(_validator("OrderUpdated").iter_errors(event)) == []
    data = event["data"]
    delta = _subtotal(data["added_items"]) - _subtotal(data["removed_items"])
    assert delta == after["total"] - before["total"] == 185000 - 40000 + 48000
    assert data["total"] == after["total"]

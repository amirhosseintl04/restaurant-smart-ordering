"""Order against `contracts/events/registry.json` (backlog I1-16, SAD 6.3, 7.2, 7.3, 7.4).

Producer side: every outbox row written by the real use cases is a valid envelope of a registry
event of `order-service`, with the registry's version and routing key. Consumer side: the
handler map equals the registry's events routed to `order-service`, each contract example
validates and is handled once, and a replay has no second effect.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from order_service.application.handlers import build_handlers
from order_service.infrastructure.models import Outbox, ProcessedEvent
from order_service.infrastructure.repository import SqlTenantStatusStore
from platform_lib.outbox import process_once

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
SERVICE = "order-service"
REGISTRY = json.loads((EVENTS_DIR / "registry.json").read_text("utf-8"))
ENTRIES = {entry["event_type"]: entry for entry in REGISTRY["events"]}
PUBLISHED = {t for t, e in ENTRIES.items() if e["producer"] == SERVICE}
CONSUMED = {t for t, e in ENTRIES.items() if SERVICE in e["consumers"]}
H = {"X-Tenant-Id": "rest_42", "X-Correlation-Id": "c-registry-1"}
HANDLERS = build_handlers(SqlTenantStatusStore)


def _validator(event_type: str) -> Draft202012Validator:
    registry = Registry().with_resources(
        (path.name, Resource.from_contents(json.loads(path.read_text("utf-8"))))
        for path in EVENTS_DIR.glob("*.schema.json")
    )
    schema = json.loads((EVENTS_DIR / ENTRIES[event_type]["schema"]).read_text("utf-8"))
    return Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())


def _errors(event_type: str, document: dict[str, Any]) -> list[str]:
    return [e.message for e in _validator(event_type).iter_errors(document)]


def test_published_envelopes_are_valid_registry_events(client, rows) -> None:
    created = client.post(
        "/internal/orders",
        json={"customer_ref": "bale:1", "items": [{"product_id": "p_12", "qty": 1}]},
        headers={**H, "Idempotency-Key": "bale:1:m1"},
    )
    assert created.status_code == 201
    edited = client.patch(
        f"/internal/orders/{created.json()['order_id']}/items",
        json={"changes": [{"op": "add", "product_id": "p_31", "qty": 2}]},
        headers={**H, "Idempotency-Key": "bale:1:m2"},
    )
    assert edited.status_code == 200

    outbox = rows(Outbox)
    assert {row.event_type for row in outbox} == {"OrderCreated", "OrderUpdated"} <= PUBLISHED
    for row in outbox:
        entry = ENTRIES[row.event_type]
        assert _errors(row.event_type, row.payload) == []
        assert row.payload["producer"] == entry["producer"]
        assert row.event_version == entry["event_version"] == row.payload["event_version"]
        assert row.routing_key == entry["routing_key"]
        assert row.tenant_id == row.payload["tenant_id"] == "rest_42"
        assert row.payload["correlation_id"] == "c-registry-1"
        assert row.published_at is None  # the relay, not the use case, publishes (SAD 6.3)


def test_a_tampered_envelope_fails_the_schema() -> None:
    example = json.loads((EVENTS_DIR / "examples" / "OrderCreated.json").read_text("utf-8"))
    assert _errors("OrderCreated", example) == []
    del example["tenant_id"]
    assert _errors("OrderCreated", example)


def test_handler_map_equals_the_registry_consumption() -> None:
    assert set(HANDLERS) == CONSUMED == {"RestaurantRegistered", "RestaurantSuspended"}


@pytest.mark.parametrize("event_type", sorted(CONSUMED))
def test_example_is_valid_handled_once_and_replay_is_ignored(
    event_type: str, sessions, restaurant_event
) -> None:
    event = restaurant_event(event_type)
    assert _errors(event_type, json.loads(event.model_dump_json())) == []

    handler = HANDLERS[event_type]
    assert asyncio.run(process_once(sessions, ProcessedEvent, event, handler)) is True
    assert asyncio.run(process_once(sessions, ProcessedEvent, event, handler)) is False

"""Notification against `contracts/events/registry.json` (backlog I1-16, SAD 6.3, 7.2, 7.3).

The handler map equals the registry's events routed to `notification-service`; every contract
example validates against its JSON Schema, is handled once (one delivery, one `would_notify`
line) and a replay changes nothing (idempotent consumer, SAD 6.3).
"""

import asyncio
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from sqlalchemy import func, select

from notification_service.application.handlers import order_event_handlers
from notification_service.infrastructure.models import Delivery, ProcessedEvent
from platform_lib.envelope import parse_envelope
from platform_lib.outbox import process_once

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
SERVICE = "notification-service"
REGISTRY = json.loads((EVENTS_DIR / "registry.json").read_text("utf-8"))
CONSUMED = sorted(e["event_type"] for e in REGISTRY["events"] if SERVICE in e["consumers"])


def _errors(event_type: str, document: dict) -> list[str]:
    registry = Registry().with_resources(
        (path.name, Resource.from_contents(json.loads(path.read_text("utf-8"))))
        for path in EVENTS_DIR.glob("*.schema.json")
    )
    entry = next(e for e in REGISTRY["events"] if e["event_type"] == event_type)
    schema = json.loads((EVENTS_DIR / entry["schema"]).read_text("utf-8"))
    validator = Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
    return [e.message for e in validator.iter_errors(document)]


def test_handler_map_equals_the_registry_consumption() -> None:
    assert sorted(order_event_handlers()) == CONSUMED
    assert CONSUMED == ["OrderCancelled", "OrderCreated", "OrderStatusChanged", "OrderUpdated"]


@pytest.mark.parametrize("event_type", CONSUMED)
def test_example_is_valid_handled_once_and_replay_is_ignored(
    event_type: str, sessions, logs, example
) -> None:
    raw = example(event_type)
    assert _errors(event_type, raw) == []

    envelope = parse_envelope(raw)
    handler = order_event_handlers()[event_type]
    assert asyncio.run(process_once(sessions, ProcessedEvent, envelope, handler)) is True
    assert asyncio.run(process_once(sessions, ProcessedEvent, envelope, handler)) is False

    async def count() -> int:
        async with sessions() as session:
            return await session.scalar(select(func.count()).select_from(Delivery))

    assert asyncio.run(count()) == 1
    assert len(logs.lines("would_notify")) == 1

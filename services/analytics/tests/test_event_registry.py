"""Analytics against `contracts/events/registry.json` (backlog I1-16, SAD 6.3, 7.2, 7.3).

The handler map equals the registry's events routed to `analytics-service`; every contract
example validates against its JSON Schema, is counted once and a replay changes nothing
(idempotent consumer, SAD 6.3).
"""

import asyncio
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from analytics_service.infrastructure.models import ProcessedEvent
from platform_lib.outbox import process_once

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
SERVICE = "analytics-service"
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


def test_handler_map_equals_the_registry_consumption(handlers) -> None:
    assert sorted(handlers) == CONSUMED
    assert len(CONSUMED) == 8


@pytest.mark.parametrize("event_type", CONSUMED)
def test_example_is_valid_counted_once_and_replay_is_ignored(
    event_type: str, sessions, handlers, make_event, tables
) -> None:
    event = make_event(event_type)
    assert _errors(event_type, json.loads(event.model_dump_json())) == []

    handler = handlers[event_type]
    assert asyncio.run(process_once(sessions, ProcessedEvent, event, handler)) is True
    assert asyncio.run(process_once(sessions, ProcessedEvent, event, handler)) is False

    assert sum(tables.counters().values()) == 1
    assert tables.processed() == {event.event_id}

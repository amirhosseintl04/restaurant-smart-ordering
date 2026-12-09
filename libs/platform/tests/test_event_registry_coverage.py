"""Event schema coverage of every registry event (backlog I1-16, SAD 6.3, 7.1, 7.2, 7.3, 7.4).

Registry-driven checks that need no service import (CLAUDE.md rule 3):

* every example validates against its JSON Schema (envelope SAD 7.1 included) and a tampered
  envelope does not;
* every event name is past tense in the routing key `<aggregate>.<event>` (SAD 7.3);
* producers and consumers: the events whose producer or consumer is implemented are verified by
  real tests inside the service folders (named below); every pair that is not implemented yet
  is a **strict xfail**, so the day someone implements it the test turns red until the real
  test replaces the entry.

An event "is implemented" when the service's source contains the quoted event name.
"""

import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

REPO_ROOT = Path(__file__).resolve().parents[3]
EVENTS_DIR = REPO_ROOT / "contracts" / "events"
REGISTRY = json.loads((EVENTS_DIR / "registry.json").read_text(encoding="utf-8"))
EVENTS = {entry["event_type"]: entry for entry in REGISTRY["events"]}

# Real producer tests: the use case writes the outbox row, the payload is validated.
PRODUCER_TESTS = {
    "RestaurantRegistered": "services/restaurant/tests/test_event_registry.py",
    "OrderCreated": "services/order/tests/test_event_registry.py",
    "OrderUpdated": "services/order/tests/test_event_registry.py",
    "MenuItemUpdated": "services/catalog/tests/test_events.py",
    "MenuItemAvailabilityChanged": "services/catalog/tests/test_events.py",
    "PromotionActivated": "services/catalog/tests/test_events.py",
    "PromotionExpired": "services/catalog/tests/test_events.py",
    "SuggestionShown": "services/conversation/tests/test_suggestions_flow.py",
    "SuggestionAccepted": "services/conversation/tests/test_suggestions_flow.py",
    "SuggestionDeclined": "services/conversation/tests/test_suggestions_flow.py",
}
# Real consumer tests: the handler accepts the contract example once and ignores a replay.
CONSUMER_TESTS = {
    "order-service": "services/order/tests/test_event_registry.py",
    "notification-service": "services/notification/tests/test_event_registry.py",
    "analytics-service": "services/analytics/tests/test_event_registry.py",
}

SCHEMA_REGISTRY = Registry().with_resources(
    (path.name, Resource.from_contents(json.loads(path.read_text(encoding="utf-8"))))
    for path in EVENTS_DIR.glob("*.schema.json")
)


def _errors(event_type: str, document: dict) -> list[str]:
    schema = json.loads((EVENTS_DIR / EVENTS[event_type]["schema"]).read_text(encoding="utf-8"))
    validator = Draft202012Validator(
        schema, registry=SCHEMA_REGISTRY, format_checker=FormatChecker()
    )
    return [error.message for error in validator.iter_errors(document)]


def _example(event_type: str) -> dict:
    return json.loads((EVENTS_DIR / "examples" / f"{event_type}.json").read_text(encoding="utf-8"))


def _source_mentions(service: str, event_type: str) -> bool:
    """True when `services/<name>/src` has the event name as a quoted string literal."""
    pattern = re.compile(rf"""["']{event_type}["']""")
    folder = REPO_ROOT / "services" / service.removesuffix("-service") / "src"
    return any(pattern.search(p.read_text("utf-8")) for p in folder.rglob("*.py"))


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


@pytest.mark.parametrize("event_type", sorted(EVENTS))
def test_example_validates_and_a_tampered_envelope_does_not(event_type: str) -> None:
    example = _example(event_type)
    assert _errors(event_type, example) == []
    for broken in (
        {k: v for k, v in example.items() if k != "tenant_id"},
        {**example, "producer": "other-service"},
        {**example, "event_type": "Wrong"},
        {k: v for k, v in example.items() if k != "correlation_id"},
    ):
        assert _errors(event_type, broken), f"{event_type} accepted {sorted(broken)}"


@pytest.mark.parametrize("event_type", sorted(EVENTS))
def test_event_name_is_past_tense_and_matches_its_routing_key(event_type: str) -> None:
    aggregate, _, event = EVENTS[event_type]["routing_key"].partition(".")
    assert _snake(event_type) in (event, f"{aggregate}_{event}")
    assert event.split("_")[-1].endswith(("ed", "shown")), f"{event} is not a past participle"


@pytest.mark.parametrize("event_type", sorted(PRODUCER_TESTS))
def test_implemented_producers_have_a_real_test(event_type: str) -> None:
    producer = EVENTS[event_type]["producer"]
    assert _source_mentions(producer, event_type)
    assert (REPO_ROOT / PRODUCER_TESTS[event_type]).is_file()


NOT_PRODUCED = sorted(t for t in EVENTS if t not in PRODUCER_TESTS)


@pytest.mark.parametrize(
    "event_type",
    [
        pytest.param(
            t,
            marks=pytest.mark.xfail(
                strict=True,
                reason=f"producer {EVENTS[t]['producer']} does not publish {t} yet; "
                "add a real producer test when it does",
            ),
        )
        for t in NOT_PRODUCED
    ],
)
def test_not_yet_produced_events_have_a_producer(event_type: str) -> None:
    assert _source_mentions(EVENTS[event_type]["producer"], event_type)


CONSUMER_PAIRS = sorted((consumer, t) for t, e in EVENTS.items() for consumer in e["consumers"])


def _pair(consumer: str, event_type: str):
    implemented = consumer in CONSUMER_TESTS
    marks = (
        []
        if implemented
        else [
            pytest.mark.xfail(
                strict=True,
                reason=f"{consumer} has no consumer yet; add a handler test when it does",
            )
        ]
    )
    return pytest.param(consumer, event_type, marks=marks, id=f"{consumer}-{event_type}")


@pytest.mark.parametrize(("consumer", "event_type"), [_pair(*p) for p in CONSUMER_PAIRS])
def test_every_consumer_handles_its_events(consumer: str, event_type: str) -> None:
    assert _source_mentions(consumer, event_type)
    assert (REPO_ROOT / CONSUMER_TESTS[consumer]).is_file()
    assert _errors(event_type, _example(event_type)) == []

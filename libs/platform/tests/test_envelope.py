"""Event envelope model against SAD 7.1 and `contracts/events/envelope.schema.json`."""

import json
import uuid
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from platform_lib.context import bound_context
from platform_lib.envelope import EventEnvelope, Producer, parse_envelope

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
SCHEMA = json.loads((EVENTS_DIR / "envelope.schema.json").read_text(encoding="utf-8"))


def _sample() -> dict:
    return json.loads((EVENTS_DIR / "examples" / "OrderCreated.json").read_text(encoding="utf-8"))


def test_sad_7_1_sample_round_trips_unchanged() -> None:
    raw = _sample()
    envelope = parse_envelope(json.dumps(raw).encode("utf-8"))
    assert envelope.event_type == "OrderCreated"
    assert envelope.occurred_at == datetime(2026, 11, 13, 10, 0, tzinfo=UTC)
    assert envelope.to_json() == raw


@pytest.mark.parametrize("example", sorted((EVENTS_DIR / "examples").glob("*.json")))
def test_every_contract_example_is_a_valid_envelope(example: Path) -> None:
    raw = json.loads(example.read_text(encoding="utf-8"))
    assert parse_envelope(raw).to_json() == raw


def test_fields_and_producers_match_the_schema() -> None:
    assert set(EventEnvelope.model_fields) == set(SCHEMA["properties"])
    assert set(SCHEMA["required"]) == set(SCHEMA["properties"])
    assert SCHEMA["additionalProperties"] is False
    assert set(get_args(Producer)) == set(SCHEMA["properties"]["producer"]["enum"])


def test_envelope_is_closed_and_data_is_open() -> None:
    raw = _sample()
    raw["data"]["field_from_the_future"] = 1
    assert parse_envelope(raw).data["field_from_the_future"] == 1
    raw["extra_envelope_field"] = "x"
    with pytest.raises(ValidationError):
        parse_envelope(raw)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_version", 0),
        ("event_version", "1"),
        ("event_version", True),
        ("event_id", "not-a-uuid"),
        ("event_type", "orderCreated"),
        ("occurred_at", "2026-11-13T10:00:00+03:30"),
        ("occurred_at", "2026-11-13T10:00:00"),
        ("producer", "notification-service"),
        ("tenant_id", "rest 42"),
        ("correlation_id", ""),
        ("correlation_id", "c" * 129),
        ("data", []),
    ],
)
def test_invalid_values_are_rejected(field: str, value: object) -> None:
    raw = _sample()
    raw[field] = value
    with pytest.raises(ValidationError):
        parse_envelope(raw)


@pytest.mark.parametrize("value", [1_763_000_000, 1_763_000_000.5])
def test_numeric_occurred_at_is_rejected_like_the_schema(value: float) -> None:
    # envelope.schema.json: occurred_at is `type: string`, so a Unix timestamp is invalid in
    # both the dict and the wire (JSON) form, even though pydantic accepts it by default.
    raw = _sample()
    raw["occurred_at"] = value
    with pytest.raises(ValidationError):
        parse_envelope(raw)
    with pytest.raises(ValidationError):
        parse_envelope(json.dumps(raw).encode("utf-8"))


@pytest.mark.parametrize("missing", sorted(SCHEMA["required"]))
def test_every_field_is_required(missing: str) -> None:
    raw = _sample()
    del raw[missing]
    with pytest.raises(ValidationError):
        parse_envelope(raw)


def test_new_fills_id_time_and_context_correlation() -> None:
    with bound_context(correlation_id="c-from-request"):
        envelope = EventEnvelope.new(
            event_type="OrderCreated",
            data={"order_id": "ord_1"},
            producer="order-service",
            tenant_id="rest_42",
        )
    assert isinstance(envelope.event_id, uuid.UUID)
    assert envelope.correlation_id == "c-from-request"
    assert envelope.event_version == 1
    assert envelope.to_json()["occurred_at"].endswith("Z")


def test_new_converts_aware_times_to_utc_and_rejects_naive_ones() -> None:
    tehran = timezone(timedelta(hours=3, minutes=30))
    envelope = EventEnvelope.new(
        event_type="OrderCreated",
        data={},
        producer="order-service",
        tenant_id="rest_42",
        occurred_at=datetime(2026, 11, 13, 13, 30, tzinfo=tehran),
    )
    assert envelope.to_json()["occurred_at"] == "2026-11-13T10:00:00Z"
    with pytest.raises(ValidationError):
        EventEnvelope.new(
            event_type="OrderCreated",
            data={},
            producer="order-service",
            tenant_id="rest_42",
            occurred_at=datetime(2026, 11, 13, 10, 0),
        )


def test_only_publishing_services_can_produce() -> None:
    with pytest.raises(ValidationError):
        EventEnvelope.new(
            event_type="OrderCreated", data={}, producer="analytics-service", tenant_id="rest_42"
        )


def test_bytes_are_utf8_json() -> None:
    envelope = parse_envelope(_sample())
    assert json.loads(envelope.to_bytes()) == _sample()

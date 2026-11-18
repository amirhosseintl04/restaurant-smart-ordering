"""Event handlers: counters, revenue, idempotency, tenant separation, retry path (SAD 6.3, 8.2)."""

import asyncio
from datetime import date

import aio_pika
import pytest

from analytics_service.domain.aggregates import COUNTED_EVENT_TYPES, InvalidEventDataError
from analytics_service.infrastructure.models import ProcessedEvent
from platform_lib.consumer import EventConsumer, Outcome
from platform_lib.outbox import process_once

DAY = date(2026, 11, 13)  # occurred_at of every contract example
QUEUE = "analytics.q"


@pytest.fixture
def apply(sessions, handlers):
    def run(envelope) -> bool:
        handler = handlers[envelope.event_type]
        return asyncio.run(process_once(sessions, ProcessedEvent, envelope, handler))

    return run


def test_one_handler_per_counted_event_type(handlers) -> None:
    assert set(handlers) == COUNTED_EVENT_TYPES


@pytest.mark.parametrize("event_type", sorted(COUNTED_EVENT_TYPES))
def test_each_event_type_increments_its_counter(event_type, apply, make_event, tables) -> None:
    assert apply(make_event(event_type)) is True
    assert apply(make_event(event_type)) is True

    assert tables.counters() == {("rest_42", DAY, event_type): 2}
    if event_type != "OrderCreated":
        assert tables.sales() == {}


def test_order_created_adds_revenue(apply, make_event, tables) -> None:
    apply(make_event("OrderCreated"))
    apply(make_event("OrderCreated", data={"total": 90000}))

    assert tables.sales() == {("rest_42", DAY): (2, 500000)}


def test_duplicate_event_id_changes_nothing(apply, make_event, tables) -> None:
    event = make_event("OrderCreated")
    assert apply(event) is True
    assert apply(event) is False

    assert tables.counters() == {("rest_42", DAY, "OrderCreated"): 1}
    assert tables.sales() == {("rest_42", DAY): (1, 410000)}
    assert tables.processed() == {event.event_id}


def test_tenants_are_separate(apply, make_event, tables) -> None:
    apply(make_event("OrderCreated"))
    apply(make_event("OrderCreated", tenant_id="rest_99", data={"total": 1000}))
    apply(make_event("SuggestionShown", tenant_id="rest_99"))

    assert tables.counters() == {
        ("rest_42", DAY, "OrderCreated"): 1,
        ("rest_99", DAY, "OrderCreated"): 1,
        ("rest_99", DAY, "SuggestionShown"): 1,
    }
    assert tables.sales() == {("rest_42", DAY): (1, 410000), ("rest_99", DAY): (1, 1000)}


def test_days_are_separate(apply, make_event, tables) -> None:
    apply(make_event("OrderCreated", occurred_at="2026-11-13T23:59:59Z"))
    apply(make_event("OrderCreated", occurred_at="2026-11-14T00:00:00Z"))

    assert tables.sales() == {
        ("rest_42", DAY): (1, 410000),
        ("rest_42", date(2026, 11, 14)): (1, 410000),
    }


def test_invalid_order_created_leaves_nothing(apply, make_event, tables) -> None:
    event = make_event("OrderCreated", data={"total": -5})
    with pytest.raises(InvalidEventDataError):
        apply(event)

    assert tables.counters() == {}
    assert tables.sales() == {}
    assert tables.processed() == set()  # not marked, so the retry runs the handler again


class FakeMessage:
    """The parts of an aio-pika incoming message the runner uses."""

    def __init__(self, body: bytes, calls: list) -> None:
        self.body = body
        self.headers: dict = {}
        self.correlation_id = None
        self.message_id = None
        self.content_type = "application/json"
        self.content_encoding = None
        self.type = None
        self._calls = calls

    async def ack(self) -> None:
        self._calls.append(("ack",))

    async def nack(self, requeue: bool = True) -> None:
        self._calls.append(("nack", requeue))


class RecordingPublisher:
    def __init__(self, calls: list) -> None:
        self._calls = calls

    async def publish(self, routing_key: str, message: aio_pika.Message) -> None:
        self._calls.append(("publish", routing_key, message.headers["x-retry-count"]))


def _consume(sessions, handlers, envelope, calls: list) -> Outcome:
    consumer = EventConsumer(QUEUE, sessions, ProcessedEvent, handlers, RecordingPublisher(calls))
    message = FakeMessage(envelope.model_dump_json().encode(), calls)
    return asyncio.run(consumer.handle(message))  # type: ignore[arg-type]


def test_failed_handler_is_republished_to_retry_before_ack(
    sessions, handlers, make_event, tables
) -> None:
    calls: list = []
    outcome = _consume(sessions, handlers, make_event("OrderCreated", data={"total": "x"}), calls)

    assert outcome is Outcome.RETRIED
    assert calls == [("publish", "analytics.q.retry.10s", 1), ("ack",)]  # F1-17 order
    assert tables.counters() == {}


def test_runner_acks_a_processed_event(sessions, handlers, make_event, tables) -> None:
    calls: list = []
    outcome = _consume(sessions, handlers, make_event("SuggestionShown"), calls)

    assert outcome is Outcome.PROCESSED
    assert calls == [("ack",)]
    assert tables.counters() == {("rest_42", DAY, "SuggestionShown"): 1}

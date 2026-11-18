"""Handlers inside `process_once`: one delivery and one log line per event, none on a duplicate.

Uses the contract examples of `contracts/events/examples/` on SQLite migrated with Alembic.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from notification_service.application.handlers import notify_order_event, order_event_handlers
from notification_service.domain.notices import InvalidOrderEventError
from notification_service.infrastructure.models import Delivery, ProcessedEvent
from platform_lib.envelope import parse_envelope
from platform_lib.outbox import process_once

ORDER_EVENTS = {
    "OrderCreated": "staff",
    "OrderUpdated": "staff",
    "OrderStatusChanged": "customer",
    "OrderCancelled": "customer",  # the example is cancelled by staff
}


async def _deliveries(sessions: async_sessionmaker) -> list[Delivery]:
    async with sessions() as session:
        return list(await session.scalars(select(Delivery)))


async def _count(sessions: async_sessionmaker, model: type) -> int:
    async with sessions() as session:
        return await session.scalar(select(func.count()).select_from(model))


def _process(sessions: async_sessionmaker, raw: dict) -> bool:
    envelope = parse_envelope(raw)
    handler = order_event_handlers()[envelope.event_type]
    return asyncio.run(process_once(sessions, ProcessedEvent, envelope, handler))


def test_handler_map_covers_the_order_events() -> None:
    assert set(order_event_handlers()) == set(ORDER_EVENTS)


@pytest.mark.parametrize(("event_type", "recipient"), ORDER_EVENTS.items())
def test_event_records_one_delivery_and_one_log_line(
    sessions: async_sessionmaker, logs, example, event_type: str, recipient: str
) -> None:
    raw = example(event_type)
    if event_type == "OrderCancelled":
        assert raw["data"]["cancelled_by"] == "staff"

    assert _process(sessions, raw) is True

    [delivery] = asyncio.run(_deliveries(sessions))
    assert delivery.tenant_id == raw["tenant_id"]
    assert delivery.event_id == uuid.UUID(raw["event_id"])
    assert delivery.event_type == event_type
    assert delivery.order_id == raw["data"]["order_id"]
    assert delivery.recipient_kind == recipient
    assert delivery.status == "logged"

    [line] = logs.lines("would_notify")
    assert line["correlation_id"] == raw["correlation_id"]
    assert line["tenant_id"] == raw["tenant_id"]
    assert line["event_id"] == raw["event_id"]
    assert line["order_id"] == raw["data"]["order_id"]
    assert line["recipient_kind"] == recipient
    assert line["event_type"] == event_type
    assert line["service"] == "notification-service"


def test_duplicate_event_has_no_second_delivery_or_log_line(
    sessions: async_sessionmaker, logs, example
) -> None:
    raw = example("OrderCreated")
    assert _process(sessions, raw) is True
    assert _process(sessions, raw) is False

    assert asyncio.run(_count(sessions, Delivery)) == 1
    assert asyncio.run(_count(sessions, ProcessedEvent)) == 1
    assert len(logs.lines("would_notify")) == 1
    assert len(logs.lines("event_duplicate_skipped")) == 1


def test_distinct_events_of_one_order_each_record_a_delivery(
    sessions: async_sessionmaker, example
) -> None:
    first = example("OrderCreated")
    second = dict(first, event_id=str(uuid.uuid4()))
    assert _process(sessions, first) is True
    assert _process(sessions, second) is True
    assert asyncio.run(_count(sessions, Delivery)) == 2


def test_invalid_data_rolls_back_delivery_and_marker(
    sessions: async_sessionmaker, logs, example
) -> None:
    raw = example("OrderStatusChanged")
    raw["data"] = {k: v for k, v in raw["data"].items() if k != "to"}

    with pytest.raises(InvalidOrderEventError):
        _process(sessions, raw)

    assert asyncio.run(_count(sessions, Delivery)) == 0
    assert asyncio.run(_count(sessions, ProcessedEvent)) == 0
    assert logs.lines("would_notify") == []


def test_notify_order_event_returns_the_notice(sessions: async_sessionmaker, example) -> None:
    envelope = parse_envelope(example("OrderStatusChanged"))

    async def run() -> str:
        async with sessions() as session, session.begin():
            notice = await notify_order_event(session, envelope)
        return notice.recipient.value

    assert asyncio.run(run()) == "customer"

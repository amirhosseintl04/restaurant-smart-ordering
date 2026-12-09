"""The `order.q` consumer handlers keep the local tenant status (SAD 6.2, 6.3, 7.3)."""

import asyncio
from datetime import timedelta

import pytest
from pydantic import ValidationError

from order_service.application.handlers import build_handlers
from order_service.infrastructure.models import ProcessedEvent, TenantStatusRow
from order_service.infrastructure.repository import SqlTenantStatusStore
from platform_lib.outbox import process_once

HANDLERS = build_handlers(SqlTenantStatusStore)


def handle(sessions, event) -> bool:
    return asyncio.run(process_once(sessions, ProcessedEvent, event, HANDLERS[event.event_type]))


def test_handles_both_restaurant_events() -> None:
    assert set(HANDLERS) == {"RestaurantRegistered", "RestaurantSuspended"}


def test_suspended_then_duplicate(sessions, rows, restaurant_event) -> None:
    event = restaurant_event("RestaurantSuspended", reason="unpaid")
    assert handle(sessions, event) is True
    assert handle(sessions, event) is False
    [row] = rows(TenantStatusRow)
    assert (row.tenant_id, row.status, row.reason) == ("rest_42", "SUSPENDED", "unpaid")
    assert len(rows(ProcessedEvent)) == 1


def test_registered_marks_active(sessions, rows, restaurant_event) -> None:
    handle(sessions, restaurant_event("RestaurantRegistered"))
    [row] = rows(TenantStatusRow)
    assert row.status == "ACTIVE" and row.reason is None


def test_older_event_does_not_override_newer(sessions, rows, restaurant_event) -> None:
    suspended = restaurant_event("RestaurantSuspended", reason="unpaid")
    registered = restaurant_event(
        "RestaurantRegistered", occurred_at=suspended.occurred_at - timedelta(minutes=1)
    )
    handle(sessions, suspended)
    assert handle(sessions, registered) is True  # processed, but stale: no effect
    assert rows(TenantStatusRow)[0].status == "SUSPENDED"


def test_tenants_are_independent(sessions, rows, restaurant_event) -> None:
    handle(sessions, restaurant_event("RestaurantSuspended", reason="x"))
    handle(sessions, restaurant_event("RestaurantRegistered", tenant="rest_99"))
    assert {(r.tenant_id, r.status) for r in rows(TenantStatusRow)} == {
        ("rest_42", "SUSPENDED"),
        ("rest_99", "ACTIVE"),
    }


def test_mismatched_restaurant_fails_and_leaves_nothing(sessions, rows, restaurant_event) -> None:
    event = restaurant_event("RestaurantSuspended", restaurant_id="rest_7")
    with pytest.raises(ValueError):
        handle(sessions, event)
    assert rows(TenantStatusRow) == [] and rows(ProcessedEvent) == []


def test_malformed_data_fails(sessions, restaurant_event) -> None:
    event = restaurant_event("RestaurantSuspended", restaurant_id="")
    with pytest.raises(ValidationError):
        handle(sessions, event)

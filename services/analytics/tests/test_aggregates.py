"""Domain rules of the aggregation (SAD 4.2, 8.1)."""

import json
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from analytics_service.domain.aggregates import (
    COUNTED_EVENT_TYPES,
    InvalidEventDataError,
    SaleRecord,
    report_day,
    sale_from_order_created,
)

REGISTRY = Path(__file__).resolve().parents[3] / "contracts" / "events" / "registry.json"


def test_report_day_is_the_utc_date() -> None:
    assert report_day(datetime(2026, 11, 13, 23, 59, 59, tzinfo=UTC)) == date(2026, 11, 13)
    tehran = timezone(timedelta(hours=3, minutes=30))
    # 01:00 in Tehran on the 14th is 21:30 UTC on the 13th.
    assert report_day(datetime(2026, 11, 14, 1, 0, tzinfo=tehran)) == date(2026, 11, 13)


def test_report_day_rejects_naive_time() -> None:
    with pytest.raises(InvalidEventDataError):
        report_day(datetime(2026, 11, 13, 10, 0))


def test_sale_is_one_order_with_the_total() -> None:
    assert sale_from_order_created({"total": 410000}) == SaleRecord(orders=1, revenue=410000)
    assert sale_from_order_created({"total": 0}) == SaleRecord(orders=1, revenue=0)


@pytest.mark.parametrize(
    "data", [{}, {"total": -1}, {"total": True}, {"total": "410000"}, {"total": 1.5}]
)
def test_sale_rejects_invalid_total(data: dict) -> None:
    with pytest.raises(InvalidEventDataError):
        sale_from_order_created(data)


def test_counted_event_types_match_registry() -> None:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    consumed = {
        event["event_type"]
        for event in registry["events"]
        if "analytics-service" in event["consumers"]
    }
    assert consumed == COUNTED_EVENT_TYPES

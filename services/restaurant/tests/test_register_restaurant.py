"""Registration use case writes the restaurant and `RestaurantRegistered` atomically (SAD 6.3).

The outbox payload is validated against `contracts/events/RestaurantRegistered.schema.json`
with `jsonschema` (backlog F1-32).
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from platform_lib.db import create_engine, session_factory
from platform_lib.settings import ServiceSettings
from restaurant_service.application.register_restaurant import register_restaurant
from restaurant_service.domain.restaurant import InvalidRestaurantError
from restaurant_service.infrastructure.models import Base, Outbox, RestaurantRow

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"


# JSON Schema validation (jsonschema, backlog F1-32) --------------------------------------------


def _validator(schema_name: str) -> Draft202012Validator:
    registry = Registry().with_resources(
        (path.name, Resource.from_contents(json.loads(path.read_text(encoding="utf-8"))))
        for path in EVENTS_DIR.glob("*.schema.json")
    )
    schema = json.loads((EVENTS_DIR / schema_name).read_text(encoding="utf-8"))
    return Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())


def validate_event(instance: dict[str, Any], schema_name: str) -> list[str]:
    return [
        f"{error.json_path}: {error.message}"
        for error in _validator(schema_name).iter_errors(instance)
    ]


def test_validator_rejects_a_broken_envelope() -> None:
    broken = {"event_type": "RestaurantRegistered", "data": {"name": ""}, "extra": 1}
    errors = validate_event(broken, "RestaurantRegistered.schema.json")
    assert any("'event_id' is a required property" in e for e in errors)
    assert any("'extra' was unexpected" in e for e in errors)
    assert any("'restaurant_id' is a required property" in e for e in errors)
    assert any(e.startswith("$.data.name:") for e in errors)


# Use case --------------------------------------------------------------------------------------


@pytest.fixture
def sessions(tmp_path: Path) -> async_sessionmaker[AsyncSession]:
    settings = ServiceSettings(
        service_name="restaurant-service",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'restaurant.db').as_posix()}",
    )
    engine = create_engine(settings)

    async def create_tables(engine: AsyncEngine) -> None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(create_tables(engine))
    yield session_factory(engine)
    asyncio.run(engine.dispose())


async def _rows(sessions: async_sessionmaker[AsyncSession]) -> tuple[list, list]:
    async with sessions() as session:
        restaurants = list(await session.scalars(select(RestaurantRow)))
        outbox = list(await session.scalars(select(Outbox)))
    return restaurants, outbox


def test_registration_writes_the_restaurant_and_one_valid_outbox_row(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    restaurant = asyncio.run(
        register_restaurant(sessions, name="کافه نارنج", plan="basic", correlation_id="corr-1")
    )
    restaurants, outbox = asyncio.run(_rows(sessions))

    assert [(r.id, r.name, r.plan, r.status) for r in restaurants] == [
        (restaurant.id, "کافه نارنج", "basic", "active")
    ]
    assert len(outbox) == 1
    row = outbox[0]
    assert row.event_type == "RestaurantRegistered"
    assert row.event_version == 1
    assert row.routing_key == "restaurant.registered"
    assert row.tenant_id == restaurant.id
    assert row.correlation_id == "corr-1"
    assert row.published_at is None
    assert str(row.event_id) == row.payload["event_id"]

    envelope = row.payload
    assert validate_event(envelope, "RestaurantRegistered.schema.json") == []
    assert envelope["tenant_id"] == envelope["data"]["restaurant_id"] == restaurant.id
    assert envelope["producer"] == "restaurant-service"
    assert envelope["data"] == {
        "restaurant_id": restaurant.id,
        "name": "کافه نارنج",
        "plan": "basic",
    }


def test_invalid_registration_writes_nothing(sessions: async_sessionmaker[AsyncSession]) -> None:
    with pytest.raises(InvalidRestaurantError):
        asyncio.run(register_restaurant(sessions, name="Naranj", plan="Not A Plan"))
    assert asyncio.run(_rows(sessions)) == ([], [])


def test_duplicate_restaurant_rolls_back_its_outbox_row(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    asyncio.run(register_restaurant(sessions, name="Naranj", plan="basic", restaurant_id="rest_1"))
    with pytest.raises(Exception, match="(?i)unique|integrity"):
        asyncio.run(
            register_restaurant(sessions, name="Other", plan="basic", restaurant_id="rest_1")
        )

    async def count() -> int:
        async with sessions() as session:
            return await session.scalar(select(func.count()).select_from(Outbox))

    assert asyncio.run(count()) == 1

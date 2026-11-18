"""Registration use case writes the restaurant and `RestaurantRegistered` atomically (SAD 6.3).

The outbox payload is validated against `contracts/events/RestaurantRegistered.schema.json`
with a small standard-library validator covering the keywords those schemas use, because the
workspace ships no JSON Schema library.
"""

import asyncio
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from platform_lib.db import create_engine, session_factory
from platform_lib.settings import ServiceSettings
from restaurant_service.application.register_restaurant import register_restaurant
from restaurant_service.domain.restaurant import InvalidRestaurantError
from restaurant_service.infrastructure.models import Base, Outbox, RestaurantRow

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"


# Minimal JSON Schema (2020-12) validator -----------------------------------------------------


def _load(name: str) -> dict[str, Any]:
    return json.loads((EVENTS_DIR / name).read_text(encoding="utf-8"))


def _resolve(ref: str, current: str) -> tuple[dict[str, Any], str]:
    file_part, _, fragment = ref.partition("#")
    file_name = file_part or current
    node: Any = _load(file_name)
    for part in filter(None, fragment.split("/")):
        node = node[part]
    return node, file_name


TYPES = {
    "object": dict,
    "string": str,
    "integer": int,
    "array": list,
    "boolean": bool,
}


def validate(instance: Any, schema: dict[str, Any], current: str, path: str = "$") -> list[str]:
    errors: list[str] = []
    if "$ref" in schema:
        target, file_name = _resolve(schema["$ref"], current)
        errors += validate(instance, target, file_name, path)
    for sub in schema.get("allOf", []):
        errors += validate(instance, sub, current, path)
    expected = schema.get("type")
    if expected is not None:
        python_type = TYPES[expected]
        is_bool = isinstance(instance, bool)
        if not isinstance(instance, python_type) or (expected == "integer" and is_bool):
            return [*errors, f"{path}: expected {expected}"]
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: not in enum")
    if isinstance(instance, str):
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: does not match {schema['pattern']}")
        if len(instance) < schema.get("minLength", 0):
            errors.append(f"{path}: too short")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: too long")
        if schema.get("format") == "uuid":
            uuid.UUID(instance)
        if schema.get("format") == "date-time":
            datetime.fromisoformat(instance)
    if isinstance(instance, int) and "minimum" in schema and instance < schema["minimum"]:
        errors.append(f"{path}: below minimum")
    if isinstance(instance, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing {key}")
        for key, value in instance.items():
            if key in properties:
                errors += validate(value, properties[key], current, f"{path}.{key}")
        if schema.get("additionalProperties") is False:
            errors += [f"{path}: unexpected {key}" for key in instance if key not in properties]
    return errors


def validate_event(instance: dict[str, Any], schema_name: str) -> list[str]:
    return validate(instance, _load(schema_name), schema_name)


def test_validator_rejects_a_broken_envelope() -> None:
    broken = {"event_type": "RestaurantRegistered", "data": {"name": ""}, "extra": 1}
    errors = validate_event(broken, "RestaurantRegistered.schema.json")
    assert any("missing event_id" in e for e in errors)
    assert any("unexpected extra" in e for e in errors)
    assert any("missing restaurant_id" in e for e in errors)
    assert any("$.data.name: too short" in e for e in errors)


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

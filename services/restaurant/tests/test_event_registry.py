"""Restaurant against `contracts/events/registry.json` (backlog I1-16, SAD 6.3, 7.2, 7.3).

The envelope the real use case writes to the outbox is the registry's `RestaurantRegistered`
(producer, version, routing key) and validates against its JSON Schema. `RestaurantSuspended`
has no producer yet (admin endpoint, a later iteration); it is tracked as a strict xfail in
`libs/platform/tests/test_event_registry_coverage.py`.
"""

import asyncio
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from platform_lib.db import create_engine, session_factory
from platform_lib.settings import ServiceSettings
from restaurant_service.application.register_restaurant import register_restaurant
from restaurant_service.infrastructure.models import Base, Outbox

EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
REGISTRY = json.loads((EVENTS_DIR / "registry.json").read_text("utf-8"))
ENTRY = next(e for e in REGISTRY["events"] if e["event_type"] == "RestaurantRegistered")


def _errors(document: dict) -> list[str]:
    registry = Registry().with_resources(
        (path.name, Resource.from_contents(json.loads(path.read_text("utf-8"))))
        for path in EVENTS_DIR.glob("*.schema.json")
    )
    schema = json.loads((EVENTS_DIR / ENTRY["schema"]).read_text("utf-8"))
    validator = Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
    return [e.message for e in validator.iter_errors(document)]


def test_outbox_envelope_is_the_registry_restaurant_registered(tmp_path: Path) -> None:
    settings = ServiceSettings(
        service_name="restaurant-service",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'restaurant.db').as_posix()}",
    )
    engine: AsyncEngine = create_engine(settings)

    async def run() -> list[Outbox]:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = session_factory(engine)
        await register_restaurant(sessions, name="کافه نارنج", plan="basic", correlation_id="c-9")
        async with sessions() as session:
            return list(await session.scalars(select(Outbox)))

    [row] = asyncio.run(run())
    asyncio.run(engine.dispose())

    assert _errors(row.payload) == []
    assert row.payload["producer"] == ENTRY["producer"] == "restaurant-service"
    assert row.event_version == ENTRY["event_version"]
    assert row.routing_key == ENTRY["routing_key"]
    assert row.payload["correlation_id"] == "c-9"
    assert row.published_at is None  # sent by the relay, never directly (SAD 6.3, ADR-10)

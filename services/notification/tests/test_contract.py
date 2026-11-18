"""Contract checks (CLAUDE.md rule 4, ADR-16).

1. The operations (path, method, operationId) of `app.openapi()` equal
   `contracts/openapi/notification.yaml` (health only, SAD 5.1).
2. The consumed events are those the registry routes to `notification.q` (SAD 7.3).
3. The Alembic migrations create exactly the tables of the SQLAlchemy models.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import yaml
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from notification_service.application.handlers import order_event_handlers
from notification_service.infrastructure.models import Base

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "contracts" / "openapi" / "notification.yaml"
REGISTRY = REPO_ROOT / "contracts" / "events" / "registry.json"
HTTP_METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}


def _operations(paths: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {
        (path, method, operation["operationId"])
        for path, operations in paths.items()
        for method, operation in operations.items()
        if method in HTTP_METHODS
    }


def test_operations_equal_contract(client: TestClient) -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["openapi"].startswith("3.1")
    assert _operations(client.app.openapi()["paths"]) == _operations(contract["paths"])


def test_handlers_cover_the_events_routed_to_notification() -> None:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    [queue] = [q for q in registry["queues"] if q["consumer"] == "notification-service"]
    assert queue["name"] == "notification.q"
    assert queue["bindings"] == ["order.*"]
    consumed = {
        event["event_type"]
        for event in registry["events"]
        if "notification-service" in event["consumers"]
    }
    assert consumed == set(order_event_handlers())
    for event in registry["events"]:
        if event["event_type"] in consumed:
            assert event["routing_key"].startswith("order.")


def test_migrations_match_models(engine: AsyncEngine) -> None:
    async def diff() -> list:
        async with engine.connect() as connection:
            return await connection.run_sync(
                lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
            )

    assert asyncio.run(diff()) == []

"""Contract checks against `contracts/openapi/analytics.yaml` (CLAUDE.md rule 4, ADR-16 G5).

1. The operations (path, method, operationId) of `app.openapi()` equal the contract's.
2. The consumer queue and its bindings are those of the event registry (SAD 7.3).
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

from analytics_service.infrastructure.models import Base
from platform_lib.topology import queue_for

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "contracts" / "openapi" / "analytics.yaml"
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


def test_consumer_queue_matches_registry() -> None:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    expected = next(q for q in registry["queues"] if q["consumer"] == "analytics-service")
    queue = queue_for("analytics-service")
    assert queue.name == expected["name"] == "analytics.q"
    assert set(queue.bindings) == set(expected["bindings"])


def test_migrations_match_models(engine: AsyncEngine) -> None:
    async def diff() -> list:
        async with engine.connect() as connection:
            return await connection.run_sync(
                lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
            )

    assert asyncio.run(diff()) == []

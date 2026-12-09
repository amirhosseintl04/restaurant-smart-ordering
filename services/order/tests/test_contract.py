"""Contract checks against `contracts/openapi/order.yaml` (CLAUDE.md rule 4, ADR-16 G5).

1. The operations (path, method, operationId) of `app.openapi()` equal the contract's, with the
   same documented parameters.
2. The `OrderCreated` example of the contract is what the seeded Catalog prices produce.
3. The consumer queue and its bindings are those of the event registry (SAD 7.3).
4. The Alembic migration creates exactly the tables of the SQLAlchemy models.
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

from order_service.infrastructure.models import Base
from platform_lib.topology import queue_for

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "contracts" / "openapi" / "order.yaml"
REGISTRY = REPO_ROOT / "contracts" / "events" / "registry.json"
HTTP_METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}


def load_contract() -> dict[str, Any]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def _operations(paths: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {
        (path, method, operation["operationId"])
        for path, operations in paths.items()
        for method, operation in operations.items()
        if method in HTTP_METHODS
    }


def test_operations_equal_contract(client: TestClient) -> None:
    contract = load_contract()
    assert contract["openapi"].startswith("3.1")
    assert _operations(client.app.openapi()["paths"]) == _operations(contract["paths"])


def test_documented_parameters_match_contract(client: TestClient) -> None:
    contract = load_contract()
    params = contract["components"]["parameters"]
    actual = client.app.openapi()["paths"]
    for path, method, _ in _operations(contract["paths"]):
        if path.startswith("/health"):
            continue
        expected = set()
        for ref in contract["paths"][path][method]["parameters"]:
            spec = params[ref["$ref"].rsplit("/", 1)[1]] if "$ref" in ref else ref
            expected.add((spec["name"].lower(), spec["in"], spec.get("required", False)))
        got = {
            (p["name"].lower(), p["in"], p.get("required", False))
            for p in actual[path][method].get("parameters", [])
        }
        assert got == expected, (path, method)


def test_order_created_example_matches_seeded_prices(client: TestClient) -> None:
    contract = load_contract()
    operation = contract["paths"]["/internal/orders"]["post"]
    request = operation["requestBody"]["content"]["application/json"]["example"]
    expected = contract["components"]["examples"]["OrderCreated"]["value"]
    response = client.post(
        "/internal/orders",
        json=request,
        headers={"X-Tenant-Id": "rest_42", "Idempotency-Key": "bale:98123456:bale-msg-55120"},
    )
    assert response.status_code == 201
    body = response.json()
    generated = {"order_id", "created_at", "updated_at"}
    assert {k: v for k, v in body.items() if k not in generated} == {
        k: v for k, v in expected.items() if k not in generated
    }


def test_consumer_queue_matches_registry() -> None:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    consumed = {
        event["routing_key"]
        for event in registry["events"]
        if "order-service" in event["consumers"]
    }
    queue = queue_for("order-service")
    assert queue.name == "order.q"
    assert queue.bindings == ("restaurant.*",)
    assert consumed == {"restaurant.registered", "restaurant.suspended"}


def test_migrations_match_models(engine: AsyncEngine) -> None:
    async def diff() -> list:
        async with engine.connect() as connection:
            return await connection.run_sync(
                lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
            )

    assert asyncio.run(diff()) == []

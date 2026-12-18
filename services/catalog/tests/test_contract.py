"""Contract checks against `contracts/openapi/catalog.yaml` (CLAUDE.md rule 4, ADR-16 G5).

1. The operations (path, method, operationId) of `app.openapi()` equal the contract's.
2. The contract's examples are what the seeded database returns: the price-quote and snapshot
   `200` examples and the `400 tenant-required` example. Generated timestamps (`quoted_at`,
   `generated_at`, `correlation_id`) are not compared; the snapshot's promotion `valid_until` is
   seed data that deliberately lies in the future (migration 0002), so it is checked for being
   a UTC time, not for the example's value. The snapshot example lists two of the three seeded
   items; each listed item must equal the seeded one.
3. The Alembic migrations create exactly the tables of the SQLAlchemy models.

The contract is read with PyYAML (backlog F1-32).
"""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from catalog_service.infrastructure.models import Base

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "contracts" / "openapi" / "catalog.yaml"
HTTP_METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}
QUOTE = "/internal/catalog/price-quote"
SNAPSHOT = "/internal/catalog/snapshot"


def load_contract() -> dict[str, Any]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


# 1. Operations ----------------------------------------------------------------------------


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
    for path, method in ((QUOTE, "post"), (SNAPSHOT, "get")):
        expected = set()
        for ref in contract["paths"][path][method]["parameters"]:
            spec = params[ref["$ref"].rsplit("/", 1)[1]] if "$ref" in ref else ref
            expected.add((spec["name"].lower(), spec["in"], spec["required"]))
        got = {
            (p["name"].lower(), p["in"], p.get("required", False))
            for p in actual[path][method]["parameters"]
        }
        assert got == expected, path


# 2. Examples ------------------------------------------------------------------------------


def _example(operation: dict[str, Any], status: str) -> Any:
    return operation["responses"][status]["content"]["application/json"]["example"]


def _is_utc_time(value: str) -> bool:
    return value.endswith("Z") and datetime.fromisoformat(value).utcoffset().total_seconds() == 0


def test_price_quote_example_matches_seed(client: TestClient) -> None:
    operation = load_contract()["paths"][QUOTE]["post"]
    request = operation["requestBody"]["content"]["application/json"]["example"]
    expected = _example(operation, "200")

    response = client.post(QUOTE, json=request, headers={"X-Tenant-Id": "rest_42"})
    assert response.status_code == 200
    body = response.json()
    assert _is_utc_time(body.pop("quoted_at"))
    expected = {k: v for k, v in expected.items() if k != "quoted_at"}
    assert body == expected


def test_snapshot_example_matches_seed(client: TestClient) -> None:
    expected = _example(load_contract()["paths"][SNAPSHOT]["get"], "200")
    response = client.get(SNAPSHOT, headers={"X-Tenant-Id": "rest_42"})
    assert response.status_code == 200
    body = response.json()
    assert _is_utc_time(body["generated_at"])
    assert body["next_cursor"] == expected["next_cursor"]

    by_id = {item["product_id"]: item for item in body["items"]}
    for example_item in expected["items"]:
        actual = dict(by_id[example_item["product_id"]])
        example_item = dict(example_item)
        if example_item["active_promotion"] is not None:
            example_promotion = dict(example_item["active_promotion"])
            actual_promotion = dict(actual["active_promotion"])
            assert _is_utc_time(actual_promotion.pop("valid_until"))
            example_promotion.pop("valid_until")
            assert actual_promotion == example_promotion
            example_item.pop("active_promotion")
            actual.pop("active_promotion")
        # The seed may carry more aliases than the illustrative contract example shows
        # (bare «همبر» and «همبرگر» were added to p_12); every example alias must be present.
        assert set(example_item.pop("aliases")) <= set(actual.pop("aliases"))
        assert actual == example_item


def test_tenant_required_example_matches(client: TestClient) -> None:
    contract = load_contract()
    expected = contract["components"]["responses"]["TenantRequired"]["content"][
        "application/problem+json"
    ]["example"]
    response = client.post(QUOTE, json={"items": [{"product_id": "p_12", "qty": 1}]})
    assert response.status_code == 400
    body = response.json()
    assert body.pop("correlation_id") == response.headers["X-Correlation-Id"]
    assert body == {k: v for k, v in expected.items() if k != "correlation_id"}


# 3. Migrations match the models -----------------------------------------------------------


def test_migrations_match_models(engine: AsyncEngine) -> None:
    async def diff() -> list:
        async with engine.connect() as connection:
            return await connection.run_sync(
                lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
            )

    assert asyncio.run(diff()) == []

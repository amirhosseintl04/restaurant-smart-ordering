"""Contract checks against `contracts/openapi/conversation.yaml` (CLAUDE.md rule 4, ADR-16 G5).

1. The operations (path, method, operationId) of `app.openapi()` equal the contract's, and the
   documented header parameters match.
2. The contract's request examples are accepted and the responses validate against the
   contract's `ChatResponse` schema; the `400 tenant-required` example matches.
3. The Alembic migrations create exactly the tables of the SQLAlchemy models.
"""

import asyncio
from pathlib import Path
from typing import Any

import yaml
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy.ext.asyncio import AsyncEngine

from conversation_service.infrastructure import suggestion_models  # noqa: F401  (registers table)
from conversation_service.infrastructure.models import Base

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "contracts" / "openapi" / "conversation.yaml"
HTTP_METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}
TENANT = "rest_42"
CHAT = "/v1/chat/messages"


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
    expected = set()
    for ref in contract["paths"][CHAT]["post"]["parameters"]:
        spec = params[ref["$ref"].rsplit("/", 1)[1]]
        expected.add((spec["name"].lower(), spec["in"], spec["required"]))
    actual = client.app.openapi()["paths"][CHAT]["post"]["parameters"]
    got = {(p["name"].lower(), p["in"], p.get("required", False)) for p in actual}
    assert got == expected


def _validator(contract: dict[str, Any], schema_name: str) -> Draft202012Validator:
    schema = {"$ref": f"#/components/schemas/{schema_name}", "components": contract["components"]}
    return Draft202012Validator(schema)


def test_request_examples_validate_and_responses_match_schema(client: TestClient) -> None:
    contract = load_contract()
    operation = contract["paths"][CHAT]["post"]
    request_validator = _validator(contract, "ChatMessageRequest")
    response_validator = _validator(contract, "ChatResponse")
    examples = operation["requestBody"]["content"]["application/json"]["examples"]
    for name, example in examples.items():
        request_validator.validate(example["value"])
        response = client.post(CHAT, json=example["value"], headers={"X-Tenant-Id": TENANT})
        assert response.status_code == 200, name
        response_validator.validate(response.json())


def test_response_example_validates() -> None:
    contract = load_contract()
    example = contract["paths"][CHAT]["post"]["responses"]["200"]["content"]["application/json"][
        "example"
    ]
    _validator(contract, "ChatResponse").validate(example)


def test_tenant_required_example_matches(client: TestClient) -> None:
    contract = load_contract()
    expected = contract["components"]["responses"]["TenantRequired"]["content"][
        "application/problem+json"
    ]["example"]
    examples = contract["paths"][CHAT]["post"]["requestBody"]["content"]["application/json"]
    response = client.post(CHAT, json=examples["examples"]["text"]["value"])
    assert response.status_code == 400
    body = response.json()
    assert body.pop("correlation_id") == response.headers["X-Correlation-Id"]
    assert body == {k: v for k, v in expected.items() if k != "correlation_id"}


def test_migrations_match_models(engine: AsyncEngine) -> None:
    async def diff() -> list:
        async with engine.connect() as connection:
            return await connection.run_sync(
                lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
            )

    assert asyncio.run(diff()) == []

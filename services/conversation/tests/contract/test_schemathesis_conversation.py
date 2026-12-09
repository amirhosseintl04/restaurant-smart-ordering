"""Schemathesis against `contracts/openapi/conversation.yaml` (skeleton criteria, ADR-16 G5, I1-16).

The contract, not the app's own OpenAPI, drives the generated requests; every response is
validated against it (status codes, content types, response schemas, server errors).
Schemathesis is not yet a declared workspace dependency, so the module is skipped unless it is
installed, e.g. `uv run --with schemathesis pytest services/conversation/tests/contract`.
"""

from pathlib import Path

import pytest

schemathesis = pytest.importorskip("schemathesis")

import yaml  # noqa: E402
from hypothesis import HealthCheck, settings  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi" / "conversation.yaml"

# `/health/ready` answers its documented 503 here (no broker in unit tests); it is checked in
# Docker Compose instead.
# The `GatewayApiKey` requirement is enforced by Kong, which this service never sees
# (conversation.yaml `GatewayApiKey`, SAD 6.2), so it is removed from the contract here;
# every other part of the contract is checked unchanged.
_contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
for _operations in _contract["paths"].values():
    for _operation in _operations.values():
        if isinstance(_operation, dict):
            _operation.pop("security", None)
schema = schemathesis.openapi.from_dict(_contract).exclude(path="/health/ready")


@pytest.fixture
def app(client):
    """The Conversation app of the conftest `client` (real migrations, Order mocked)."""
    return client.app


@schema.parametrize()
@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_conversation_conforms_to_contract(case, app) -> None:
    case.call_and_validate(app=app)

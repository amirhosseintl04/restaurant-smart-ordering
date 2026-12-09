"""Schemathesis against `contracts/openapi/identity.yaml` (ADR-16 G5, backlog I1-16).

The contract, not the app's own OpenAPI, drives the generated requests; every response is
validated against it. The app runs in-process on the conftest's SQLite database (no Docker).
`/health/ready` answers its documented 503 here (no broker in unit tests); it is checked in
Docker Compose instead.
"""

from pathlib import Path

import pytest

schemathesis = pytest.importorskip("schemathesis")

from hypothesis import HealthCheck, settings  # noqa: E402
from schemathesis.checks import positive_data_acceptance  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi" / "identity.yaml"

schema = schemathesis.openapi.from_path(CONTRACT).exclude(path="/health/ready")

# A schema-valid lookup of an unknown channel identity is the documented `404 not-found`
# (a guest, identity.yaml), not an acceptance failure.
BUSINESS_REJECTIONS = {"get_customer_by_channel"}


@pytest.fixture
def app(client):
    return client.app


@schema.parametrize()
@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_identity_conforms_to_contract(case, app) -> None:
    operation_id = case.operation.definition.raw.get("operationId")
    excluded = [positive_data_acceptance] if operation_id in BUSINESS_REJECTIONS else []
    case.call_and_validate(app=app, excluded_checks=excluded)

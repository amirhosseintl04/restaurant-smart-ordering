"""Schemathesis against `contracts/openapi/analytics.yaml` (skeleton criteria, ADR-16 G5).

The contract drives the generated requests; every response is validated against it.
`/health/ready` answers its documented 503 here (no broker in unit tests); it is checked in
Docker Compose instead.
"""

from pathlib import Path

import pytest

schemathesis = pytest.importorskip("schemathesis")

from hypothesis import HealthCheck, settings  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi" / "analytics.yaml"

schema = schemathesis.openapi.from_path(CONTRACT).exclude(path="/health/ready")


@pytest.fixture
def app(client):
    return client.app


@schema.parametrize()
@settings(
    max_examples=10,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_analytics_conforms_to_contract(case, app) -> None:
    case.call_and_validate(app=app)

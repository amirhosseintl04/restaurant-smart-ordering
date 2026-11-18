"""Schemathesis against `contracts/openapi/notification.yaml` (skeleton criteria, ADR-16 G5).

The contract, not the app's own OpenAPI, drives the generated requests; every response is
validated against it. The module is skipped when Schemathesis is not installed.
"""

from pathlib import Path

import pytest

schemathesis = pytest.importorskip("schemathesis")

from hypothesis import HealthCheck, settings  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi" / "notification.yaml"

# `/health/ready` answers its documented 503 here (no broker in unit tests); it is checked in
# Docker Compose instead.
schema = schemathesis.openapi.from_path(CONTRACT).exclude(path="/health/ready")


@pytest.fixture
def app(client):
    """The Notification app of the conftest `client` (real migrations, no broker)."""
    return client.app


@schema.parametrize()
@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_notification_conforms_to_contract(case, app) -> None:
    case.call_and_validate(app=app)

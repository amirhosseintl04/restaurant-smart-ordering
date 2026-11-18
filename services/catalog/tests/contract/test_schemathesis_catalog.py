"""Schemathesis against `contracts/openapi/catalog.yaml` (skeleton criteria, ADR-16 G5, I1-16).

The contract, not the app's own OpenAPI, drives the generated requests; every response is
validated against it (status codes, content types, response schemas, server errors).
Schemathesis is not yet a declared workspace dependency, so the module is skipped unless it is
installed, e.g. `uv run --with schemathesis pytest services/catalog/tests/contract`.
"""

from pathlib import Path

import pytest

schemathesis = pytest.importorskip("schemathesis")

from hypothesis import HealthCheck, settings  # noqa: E402
from schemathesis.checks import positive_data_acceptance  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi" / "catalog.yaml"

# `/health/ready` answers its documented 503 here (no broker in unit tests); it is checked in
# Docker Compose instead.
schema = schemathesis.openapi.from_path(CONTRACT).exclude(path="/health/ready")


@pytest.fixture
def app(client):
    """The Catalog app of the conftest `client` (real migrations, seeded rest_42)."""
    return client.app


@schema.parametrize()
@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_catalog_conforms_to_contract(case, app) -> None:
    # A cursor is opaque (catalog.yaml `Cursor`): any string is schema-valid, but one the
    # service never issued is rightly answered with 422 `validation-error`.
    forged_cursor = bool(case.query and "cursor" in case.query)
    excluded = [positive_data_acceptance] if forged_cursor else []
    case.call_and_validate(app=app, excluded_checks=excluded)

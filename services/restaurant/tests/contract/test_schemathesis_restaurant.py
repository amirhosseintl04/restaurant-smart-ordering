"""Schemathesis against `contracts/openapi/restaurant.yaml` (ADR-16 G5, backlog I1-16).

The contract, not the app's own OpenAPI, drives the generated requests; every response is
validated against it. The app runs in-process with an in-memory SQLite engine and no broker
(no Docker). `/health/ready` answers its documented 503 here; it is checked in Docker Compose
instead. Iteration 1 exposes only the health probes (restaurant.yaml).
"""

from pathlib import Path

import pytest

schemathesis = pytest.importorskip("schemathesis")

from hypothesis import HealthCheck, settings  # noqa: E402

from platform_lib.db import create_engine  # noqa: E402
from platform_lib.settings import ServiceSettings  # noqa: E402
from restaurant_service.api.app import create_restaurant_app  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi" / "restaurant.yaml"

schema = schemathesis.openapi.from_path(CONTRACT).exclude(path="/health/ready")


@pytest.fixture
def app():
    cfg = ServiceSettings(service_name="restaurant-service", database_url="sqlite+aiosqlite://")
    return create_restaurant_app(cfg, engine=create_engine(cfg), configure_logs=False)


@schema.parametrize()
@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_restaurant_conforms_to_contract(case, app) -> None:
    case.call_and_validate(app=app)

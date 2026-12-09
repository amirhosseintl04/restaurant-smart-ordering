"""The app exposes exactly the operations of `contracts/openapi/restaurant.yaml` (SAD 7.4, 11.1).

The YAML is read with PyYAML (backlog F1-32). Schemathesis runs against the app in
`tests/contract/test_schemathesis_restaurant.py` (ADR-16).
"""

from pathlib import Path

import yaml

from platform_lib.db import create_engine
from platform_lib.settings import ServiceSettings
from restaurant_service.api.app import create_restaurant_app

CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "openapi" / "restaurant.yaml"
METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}


def contract_operations() -> set[tuple[str, str, str]]:
    paths = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["paths"]
    return {
        (method, path, operation["operationId"])
        for path, item in paths.items()
        for method, operation in item.items()
        if method in METHODS
    }


def app_operations() -> set[tuple[str, str, str]]:
    settings = ServiceSettings(
        service_name="restaurant-service", database_url="sqlite+aiosqlite://"
    )
    app = create_restaurant_app(settings, engine=create_engine(settings), configure_logs=False)
    spec = app.openapi()
    return {
        (method, path, op["operationId"])
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in METHODS
    }


def test_contract_reader_finds_the_health_operations() -> None:
    assert contract_operations() == {
        ("get", "/health/live", "health_live"),
        ("get", "/health/ready", "health_ready"),
    }


def test_app_operations_equal_the_contract() -> None:
    assert app_operations() == contract_operations()


def test_ready_documents_the_503_response() -> None:
    settings = ServiceSettings(
        service_name="restaurant-service", database_url="sqlite+aiosqlite://"
    )
    app = create_restaurant_app(settings, engine=create_engine(settings), configure_logs=False)
    responses = app.openapi()["paths"]["/health/ready"]["get"]["responses"]
    assert {"200", "503"} <= set(responses)

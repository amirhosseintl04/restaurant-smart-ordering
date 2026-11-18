"""The app exposes exactly the operations of `contracts/openapi/restaurant.yaml` (SAD 7.4, 11.1).

The YAML is read with a line scanner (paths at two spaces, methods at four, `operationId` at
six under `paths:`) because the workspace ships no YAML parser. Schemathesis runs against the
live service in the reviewer's contract tests (ADR-16).
"""

import re
from pathlib import Path

from platform_lib.db import create_engine
from platform_lib.settings import ServiceSettings
from restaurant_service.api.app import create_restaurant_app

CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "openapi" / "restaurant.yaml"
METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}


def contract_operations() -> set[tuple[str, str, str]]:
    operations: set[tuple[str, str, str]] = set()
    in_paths = False
    path = method = None
    for line in CONTRACT.read_text(encoding="utf-8").splitlines():
        if re.match(r"^\S", line):
            in_paths = line.rstrip() == "paths:"
            continue
        if not in_paths:
            continue
        if m := re.match(r"^  (/\S*):\s*$", line):
            path, method = m.group(1), None
        elif (m := re.match(r"^    ([a-z]+):\s*$", line)) and m.group(1) in METHODS:
            method = m.group(1)
        elif (m := re.match(r"^      operationId:\s*(\S+)\s*$", line)) and path and method:
            operations.add((method, path, m.group(1)))
    return operations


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


def test_contract_scanner_finds_the_health_operations() -> None:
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

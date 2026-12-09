"""The exported OpenAPI matches the operations of contracts/openapi/identity.yaml (ADR-16 G5).

Checks that the set of operations (method + path) is equal and that every response status
declared in the contract is declared by the app. Full schema compatibility is verified by
Schemathesis (`tests/contract/test_schemathesis_identity.py`). The contract is read with
PyYAML (backlog F1-32).
"""

from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI

CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "openapi" / "identity.yaml"
METHODS = ("get", "put", "post", "patch", "delete", "head", "options")

Operations = dict[tuple[str, str], set[str]]


def contract_operations(text: str) -> Operations:
    paths = yaml.safe_load(text)["paths"]
    return {
        (method.upper(), path): {str(status) for status in operation["responses"]}
        for path, item in paths.items()
        for method, operation in item.items()
        if method in METHODS
    }


def app_operations(app: FastAPI) -> Operations:
    return {
        (method.upper(), path): {str(status) for status in operation.get("responses", {})}
        for path, item in app.openapi()["paths"].items()
        for method, operation in item.items()
        if method in METHODS
    }


@pytest.fixture(scope="module")
def contract() -> Operations:
    operations = contract_operations(CONTRACT.read_text(encoding="utf-8"))
    assert operations, "no operations parsed from the contract"
    return operations


def test_reader_reads_the_contract(contract: Operations) -> None:
    assert contract[("GET", "/internal/customers/by-channel")] == {
        "200",
        "400",
        "404",
        "422",
        "default",
    }
    assert contract[("GET", "/health/ready")] == {"200", "503"}


def test_operations_equal_the_contract(app_factory, broker, contract: Operations) -> None:
    assert set(app_operations(app_factory(broker))) == set(contract)


def test_contract_response_statuses_are_declared(app_factory, broker, contract: Operations) -> None:
    exported = app_operations(app_factory(broker))
    for operation, statuses in contract.items():
        missing = statuses - exported[operation]
        assert not missing, f"{operation} lacks responses {sorted(missing)}"


def test_operation_ids_match_the_contract(app_factory, broker) -> None:
    paths = app_factory(broker).openapi()["paths"]
    assert paths["/health/live"]["get"]["operationId"] == "health_live"
    assert paths["/health/ready"]["get"]["operationId"] == "health_ready"
    lookup = paths["/internal/customers/by-channel"]["get"]
    assert lookup["operationId"] == "get_customer_by_channel"
    parameters = {(p["in"], p["name"]): p.get("required", False) for p in lookup["parameters"]}
    assert parameters == {
        ("header", "X-Tenant-Id"): True,
        ("header", "X-Correlation-Id"): False,
        ("query", "channel"): True,
        ("query", "external_user_id"): True,
    }

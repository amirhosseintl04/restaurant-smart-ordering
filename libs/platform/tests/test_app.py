"""App factory: middleware, RFC 9457 problems and health endpoints (SAD 8.2, 11.1, 11.5, 13.2)."""

import asyncio
import io
import json

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from platform_lib.app import create_app, tenant_id
from platform_lib.context import current_correlation_id, current_tenant_id
from platform_lib.logs import configure_logging, get_logger
from platform_lib.problems import PROBLEM_BASE_URI, ProblemError, ProblemType
from platform_lib.settings import ServiceSettings

PROBLEM_JSON = "application/problem+json"


class Line(BaseModel):
    product_id: str
    qty: int = Field(ge=1)


class Quote(BaseModel):
    items: list[Line]


def _app(checks: dict | None = None) -> FastAPI:
    settings = ServiceSettings(service_name="order-service")
    app = create_app(
        settings,
        readiness_checks=checks or {"database": lambda: True, "broker": lambda: True},
        configure_logs=False,
    )

    @app.get("/internal/echo")
    async def echo(tenant: str = Depends(tenant_id)) -> dict:
        return {
            "tenant": tenant,
            "context_tenant": current_tenant_id(),
            "context_correlation": current_correlation_id(),
        }

    @app.post("/internal/quote")
    async def quote(body: Quote) -> dict:
        return {"lines": len(body.items)}

    @app.get("/internal/unavailable")
    async def unavailable() -> dict:
        raise ProblemError(
            ProblemType.ITEM_UNAVAILABLE,
            detail="Product p_12 is not available right now.",
            unavailable_items=["p_12"],
        )

    @app.get("/internal/boom")
    async def boom() -> dict:
        raise RuntimeError("secret connection string postgresql://u:pw@db")

    return app


@pytest.fixture
def client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


TENANT = {"X-Tenant-Id": "rest_42"}


# Correlation ------------------------------------------------------------------------------


def test_correlation_id_is_echoed(client: TestClient) -> None:
    response = client.get("/internal/echo", headers={**TENANT, "X-Correlation-Id": "c-7d1e3a90"})
    assert response.status_code == 200
    assert response.headers["X-Correlation-Id"] == "c-7d1e3a90"
    assert response.json()["context_correlation"] == "c-7d1e3a90"


def test_correlation_id_is_generated_when_absent_or_invalid(client: TestClient) -> None:
    first = client.get("/health/live")
    second = client.get("/health/live", headers={"X-Correlation-Id": "x" * 129})
    generated = first.headers["X-Correlation-Id"]
    assert generated and generated != second.headers["X-Correlation-Id"]
    assert len(second.headers["X-Correlation-Id"]) <= 128


def test_context_does_not_leak_after_the_request(client: TestClient) -> None:
    client.get("/internal/echo", headers={**TENANT, "X-Correlation-Id": "c-1"})
    assert current_correlation_id() is None
    assert current_tenant_id() is None


# Tenant -----------------------------------------------------------------------------------


def test_tenant_is_bound_to_request_state_and_context(client: TestClient) -> None:
    body = client.get("/internal/echo", headers=TENANT).json()
    assert body["tenant"] == "rest_42"
    assert body["context_tenant"] == "rest_42"


@pytest.mark.parametrize("path", ["/internal/echo", "/v1/orders", "/v1"])
@pytest.mark.parametrize("headers", [{}, {"X-Tenant-Id": "  "}])
def test_tenant_is_required_on_v1_and_internal(
    client: TestClient, path: str, headers: dict
) -> None:
    response = client.get(path, headers={**headers, "X-Correlation-Id": "c-7d1e3a90"})
    assert response.status_code == 400
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.headers["X-Correlation-Id"] == "c-7d1e3a90"
    assert response.json() == {
        "type": "https://api.example.com/problems/tenant-required",
        "title": "Tenant required",
        "status": 400,
        "detail": "The X-Tenant-Id header is missing.",
        "instance": path,
        "correlation_id": "c-7d1e3a90",
    }


def test_malformed_tenant_is_a_validation_error(client: TestClient) -> None:
    response = client.get("/internal/echo", headers={"X-Tenant-Id": "rest 42; drop"})
    assert response.status_code == 422
    assert response.json()["errors"][0]["pointer"] == "header.x-tenant-id"


def test_health_and_other_paths_need_no_tenant(client: TestClient) -> None:
    assert client.get("/health/live").status_code == 200
    assert client.get("/versions").status_code == 404  # not under /v1


# Problems ---------------------------------------------------------------------------------


def test_problem_error_renders_the_sad_11_5_sample(client: TestClient) -> None:
    response = client.get(
        "/internal/unavailable", headers={**TENANT, "X-Correlation-Id": "c-7d1e3a90"}
    )
    assert response.status_code == 409
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json() == {
        "type": "https://api.example.com/problems/item-unavailable",
        "title": "Item unavailable",
        "status": 409,
        "detail": "Product p_12 is not available right now.",
        "instance": "/internal/unavailable",
        "correlation_id": "c-7d1e3a90",
        "unavailable_items": ["p_12"],
    }


def test_request_validation_error_lists_pointers(client: TestClient) -> None:
    response = client.post(
        "/internal/quote", headers=TENANT, json={"items": [{"product_id": "p_12", "qty": 0}]}
    )
    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["type"] == PROBLEM_BASE_URI + "validation-error"
    assert body["correlation_id"] == response.headers["X-Correlation-Id"]
    assert body["errors"] == [
        {"pointer": "body.items.0.qty", "detail": "Input should be greater than or equal to 1"}
    ]


def test_unexpected_error_is_500_without_internals(client: TestClient) -> None:
    response = client.get("/internal/boom", headers={**TENANT, "X-Correlation-Id": "c-err"})
    assert response.status_code == 500
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.headers["X-Correlation-Id"] == "c-err"
    body = response.json()
    assert body["type"] == PROBLEM_BASE_URI + "internal-error"
    assert body["correlation_id"] == "c-err"
    assert "secret" not in response.text and "RuntimeError" not in response.text


def test_unknown_route_is_a_not_found_problem(client: TestClient) -> None:
    response = client.get("/internal/nothing-here", headers=TENANT)
    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["type"] == PROBLEM_BASE_URI + "not-found"


def test_wrong_method_keeps_its_status(client: TestClient) -> None:
    response = client.delete("/health/live")
    assert response.status_code == 405
    assert response.json()["type"] == PROBLEM_BASE_URI + "method-not-allowed"
    assert "allow" in response.headers


def test_every_contract_problem_type_is_available() -> None:
    expected = {
        "tenant-required": 400,
        "validation-error": 422,
        "not-found": 404,
        "item-unavailable": 409,
        "unknown-item": 422,
        "order-not-editable": 409,
        "item-not-in-order": 422,
        "empty-order": 422,
        "idempotency-key-reused": 422,
        "restaurant-suspended": 403,
        "upstream-unavailable": 503,
        "internal-error": 500,
    }
    assert {p.slug: p.status for p in ProblemType} == expected


def test_extensions_cannot_override_standard_members() -> None:
    with pytest.raises(ValueError):
        ProblemError(ProblemType.NOT_FOUND, status=200)


# Health -----------------------------------------------------------------------------------


def test_live_answers_ok(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_answers_200_when_all_checks_pass(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "broker": "ok"}}


def test_ready_answers_503_when_a_check_fails() -> None:
    async def database() -> bool:
        return True

    def broker() -> bool:
        raise ConnectionError("broker down")

    client = TestClient(_app({"database": database, "broker": broker}))
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "broker": "failed"},
    }


def test_ready_treats_a_slow_check_as_failed() -> None:
    async def slow() -> bool:
        await asyncio.sleep(5)
        return True

    settings = ServiceSettings(service_name="order-service")
    app = create_app(
        settings,
        readiness_checks={"database": slow, "broker": lambda: False},
        check_timeout_s=0.05,
        configure_logs=False,
    )
    body = TestClient(app).get("/health/ready").json()
    assert body["checks"] == {"database": "failed", "broker": "failed"}


def test_factory_requires_the_contract_checks() -> None:
    with pytest.raises(ValueError, match="broker"):
        create_app(
            ServiceSettings(service_name="order-service"),
            readiness_checks={"database": lambda: True},
            configure_logs=False,
        )


# Logs -------------------------------------------------------------------------------------


def test_request_logs_carry_service_correlation_and_tenant() -> None:
    stream = io.StringIO()
    configure_logging("order-service", "INFO", stream=stream)
    try:
        app = _app()

        @app.get("/internal/log")
        async def log_something() -> dict:
            get_logger("test").info("order_received")
            return {}

        TestClient(app).get("/internal/log", headers={**TENANT, "X-Correlation-Id": "c-log"})
    finally:
        configure_logging("test", "WARNING")
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line]
    record = next(line for line in lines if line["event"] == "order_received")
    assert record["service"] == "order-service"
    assert record["level"] == "info"
    assert record["correlation_id"] == "c-log"
    assert record["tenant_id"] == "rest_42"
    assert record["event_id"] is None
    assert record["timestamp"].endswith("Z")

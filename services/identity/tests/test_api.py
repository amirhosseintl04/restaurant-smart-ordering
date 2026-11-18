"""HTTP behaviour of the Identity service (identity.yaml; SAD 8.2, 11.1, 11.3, 13.2)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import NullPool

from identity_service.api import app as app_module
from identity_service.api.app import build_app
from platform_lib.db import create_engine
from platform_lib.settings import ServiceSettings

PROBLEM_JSON = "application/problem+json"
PATH = "/internal/customers/by-channel"
TENANT_42 = {"X-Tenant-Id": "rest_42"}
ALI = {"channel": "bale", "external_user_id": "98123456"}


# Health -----------------------------------------------------------------------------------


def test_health_live(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_ready_checks_database_and_broker(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "broker": "ok"}}


def test_health_ready_is_503_while_the_broker_is_not_connected(client: TestClient, broker) -> None:
    broker.connection = None
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "broker": "failed"},
    }


def test_lifespan_starts_and_closes_the_broker(app_factory, broker) -> None:
    with TestClient(app_factory(broker)):
        assert broker.started
        assert not broker.closed
    assert broker.closed


class FakeRelay:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def start(self) -> None:
        self.log.append("relay started")

    async def stop(self) -> None:
        self.log.append("relay stopped")


def test_lifespan_runs_the_outbox_relay_after_the_broker(database_url, broker) -> None:
    log: list[str] = []
    settings = ServiceSettings(service_name="identity-service", database_url=database_url)
    app = build_app(
        settings,
        engine=create_engine(settings, poolclass=NullPool),
        broker=broker,
        relay=FakeRelay(log),
        configure_logs=False,
    )
    with TestClient(app):
        assert broker.started
        assert log == ["relay started"]
    assert log == ["relay started", "relay stopped"]
    assert broker.closed


# Lookup -----------------------------------------------------------------------------------


def test_lookup_returns_the_member_customer(client: TestClient) -> None:
    response = client.get(PATH, params=ALI, headers={**TENANT_42, "X-Correlation-Id": "c-7d1e3a90"})
    assert response.status_code == 200
    assert response.headers["X-Correlation-Id"] == "c-7d1e3a90"
    assert response.json() == {
        "customer_id": "cus_9001",
        "channel": "bale",
        "external_user_id": "98123456",
        "display_name": "علی",
        "registered_at": "2026-11-13T09:40:12Z",
    }


def test_guest_answers_404_not_found(client: TestClient) -> None:
    response = client.get(
        PATH, params={"channel": "bale", "external_user_id": "555"}, headers=TENANT_42
    )
    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["type"] == "https://api.example.com/problems/not-found"
    assert body["status"] == 404
    assert body["instance"] == PATH
    assert body["correlation_id"] == response.headers["X-Correlation-Id"]


def test_customer_of_another_tenant_is_invisible(client: TestClient) -> None:
    other = client.get(PATH, params=ALI, headers={"X-Tenant-Id": "rest_99"})
    assert other.status_code == 404

    # The same Bale user is a different member customer in restaurant 77.
    own = client.get(PATH, params=ALI, headers={"X-Tenant-Id": "rest_77"})
    assert own.status_code == 200
    assert own.json()["customer_id"] == "cus_7001"
    assert own.json()["display_name"] is None


def test_two_channel_identities_resolve_to_the_same_customer(client: TestClient) -> None:
    bale = client.get(PATH, params=ALI, headers=TENANT_42)
    web = client.get(
        PATH, params={"channel": "web", "external_user_id": "w-ali-1"}, headers=TENANT_42
    )
    assert bale.status_code == web.status_code == 200
    assert bale.json()["customer_id"] == web.json()["customer_id"] == "cus_9001"
    # The response echoes the identity that was looked up (`Customer` in identity.yaml).
    assert web.json() == {
        "customer_id": "cus_9001",
        "channel": "web",
        "external_user_id": "w-ali-1",
        "display_name": "علی",
        "registered_at": "2026-11-13T09:40:12Z",
    }


def test_web_identity_of_one_tenant_is_invisible_to_another(client: TestClient) -> None:
    response = client.get(
        PATH,
        params={"channel": "web", "external_user_id": "w-ali-1"},
        headers={"X-Tenant-Id": "rest_77"},
    )
    assert response.status_code == 404


@pytest.mark.parametrize("headers", [{}, {"X-Tenant-Id": "  "}])
def test_missing_tenant_header_answers_400_tenant_required(
    client: TestClient, headers: dict
) -> None:
    response = client.get(PATH, params=ALI, headers=headers)
    assert response.status_code == 400
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["type"] == "https://api.example.com/problems/tenant-required"


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"external_user_id": "98123456"}, "query.channel"),
        ({"channel": "Bale", "external_user_id": "98123456"}, "query.channel"),
        ({"channel": "bale"}, "query.external_user_id"),
        ({"channel": "bale", "external_user_id": ""}, "query.external_user_id"),
        ({"channel": "bale", "external_user_id": "x" * 129}, "query.external_user_id"),
    ],
)
def test_invalid_query_answers_422_validation_error(
    client: TestClient, params: dict, pointer: str
) -> None:
    response = client.get(PATH, params=params, headers=TENANT_42)
    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["type"] == "https://api.example.com/problems/validation-error"
    assert pointer in [error["pointer"] for error in body["errors"]]


# Module ------------------------------------------------------------------------------------


def test_app_module_exposes_only_app_lazily() -> None:
    with pytest.raises(AttributeError):
        app_module.not_an_attribute  # noqa: B018

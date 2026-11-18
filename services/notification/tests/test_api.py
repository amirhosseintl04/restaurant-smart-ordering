"""Health endpoints (SAD 13.2): live always, ready only with database and broker."""

from fastapi.testclient import TestClient


class OpenConnection:
    is_closed = False


def test_live(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_reports_broker_failed_without_connection(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "broker": "failed"},
    }


def test_ready_with_database_and_broker(client: TestClient) -> None:
    client.app.state.broker.connection = OpenConnection()
    try:
        response = client.get("/health/ready")
    finally:
        client.app.state.broker.connection = None
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "broker": "ok"}}


def test_health_needs_no_tenant_and_echoes_correlation_id(client: TestClient) -> None:
    response = client.get("/health/live", headers={"X-Correlation-Id": "c-test-1"})
    assert response.status_code == 200
    assert response.headers["X-Correlation-Id"] == "c-test-1"

"""App wiring: lifespan components, health endpoints, configuration (SAD 13.2, F1-29)."""

import pytest
from fastapi.testclient import TestClient

from order_service.api.app import OrderSettings, build_app


class FakeComponent:
    def __init__(self, log: list[str], name: str) -> None:
        self.log, self.name = log, name

    def start(self) -> None:
        self.log.append(f"start {self.name}")

    async def stop(self) -> None:
        self.log.append(f"stop {self.name}")


def test_relay_and_consumer_run_in_the_lifespan(engine) -> None:
    log: list[str] = []

    async def runner(*args, stop, **kwargs) -> None:
        log.append("consumer ran")
        await stop.wait()

    settings = OrderSettings(
        service_name="order-service",
        database_url="sqlite://",
        rabbitmq_url="amqp://guest:guest@127.0.0.1:1/",
        catalog_base_url="http://catalog-svc:8000",
    )
    app = build_app(
        settings,
        engine=engine,
        consumer_engine=engine,
        relay=FakeComponent(log, "relay"),
        runner=runner,
        configure_logs=False,
    )
    with TestClient(app) as client:
        assert client.get("/health/live").json() == {"status": "ok"}
        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["checks"] == {"database": "ok", "broker": "failed"}
    assert log[0] == "start relay" and "consumer ran" in log and log[-1] == "stop relay"
    assert app.state.consumer.name == "order-service-consumer"


def test_catalog_base_url_is_required(engine) -> None:
    settings = OrderSettings(service_name="order-service", database_url="sqlite://")
    with pytest.raises(ValueError, match="CATALOG_BASE_URL"):
        build_app(settings, engine=engine, consumer_engine=engine, configure_logs=False)


def test_settings_read_catalog_url_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("SERVICE_NAME", "order-service")
    monkeypatch.setenv("CATALOG_BASE_URL", "http://catalog-svc:8000")
    assert OrderSettings().catalog_base_url == "http://catalog-svc:8000"  # type: ignore[call-arg]

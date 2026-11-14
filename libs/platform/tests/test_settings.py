"""Settings loader: generic variables and the pool budget (backlog F1-10)."""

import pytest
from pydantic import ValidationError

from platform_lib.settings import ServiceSettings

VARIABLES = (
    "SERVICE_NAME",
    "DATABASE_URL",
    "RABBITMQ_URL",
    "EVENTS_EXCHANGE",
    "ENVIRONMENT",
    "LOG_LEVEL",
    "DB_POOL_SIZE",
    "DB_MAX_OVERFLOW",
    "DB_POOL_TIMEOUT",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


def test_reads_the_compose_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVICE_NAME", "order-service")
    monkeypatch.setenv("DATABASE_URL", "postgresql://order:pw@postgres:5432/order_db")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://user:pw@rabbitmq:5672/")
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    settings = ServiceSettings()
    assert settings.service_name == "order-service"
    assert settings.database_url.endswith("/order_db")
    assert settings.rabbitmq_url.startswith("amqp://")
    assert settings.environment == "test"
    assert settings.log_level == "DEBUG"


def test_empty_compose_values_fall_back_to_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # Compose renders `EVENTS_EXCHANGE: ${EVENTS_EXCHANGE}` as an empty string when unset.
    monkeypatch.setenv("SERVICE_NAME", "order-service")
    monkeypatch.setenv("EVENTS_EXCHANGE", "")
    monkeypatch.setenv("LOG_LEVEL", "")
    settings = ServiceSettings()
    assert settings.events_exchange == "domain.events"
    assert settings.log_level == "INFO"


def test_service_name_is_required() -> None:
    with pytest.raises(ValidationError):
        ServiceSettings()


def test_rejects_an_unknown_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVICE_NAME", "order-service")
    monkeypatch.setenv("LOG_LEVEL", "LOUD")
    with pytest.raises(ValidationError):
        ServiceSettings()


def test_default_pool_budget_fits_the_shared_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """7 services x (API + relay process) must stay well under max_connections 100."""
    monkeypatch.setenv("SERVICE_NAME", "order-service")
    settings = ServiceSettings()
    assert 7 * 2 * settings.max_db_connections <= 80


def test_pool_budget_is_configurable_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVICE_NAME", "order-service")
    monkeypatch.setenv("DB_POOL_SIZE", "4")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "0")
    assert ServiceSettings().max_db_connections == 4
    monkeypatch.setenv("DB_POOL_SIZE", "0")
    with pytest.raises(ValidationError):
        ServiceSettings()

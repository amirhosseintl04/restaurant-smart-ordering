"""Settings loader for the generic service variables (SAD 12.3, CLAUDE.md security rule).

Values come from the environment only, which Docker Compose fills from `.env`
(`deploy/docker-compose.yml`). No `.env` file is read here, so no secret can be picked up from
the working directory. Services subclass `ServiceSettings` to add their own variables, for
example `CATALOG_BASE_URL`.
"""

from functools import lru_cache
from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_EVENTS_EXCHANGE = "domain.events"


class ServiceSettings(BaseSettings):
    """Variables every service receives (`x-service-env` and the per-service block in compose)."""

    model_config = SettingsConfigDict(
        # Compose passes `${VAR}` as an empty string when VAR is unset; treat that as unset so
        # the default applies.
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
    )

    service_name: str = Field(min_length=1, description="SERVICE_NAME, e.g. order-service")
    environment: str = Field(default="development", description="ENVIRONMENT (SAD 12.3)")
    log_level: str = Field(default="INFO", description="LOG_LEVEL, a standard logging level")
    database_url: str | None = Field(default=None, description="DATABASE_URL of the own database")
    rabbitmq_url: str | None = Field(default=None, description="RABBITMQ_URL (AMQP)")
    events_exchange: str = Field(default=DEFAULT_EVENTS_EXCHANGE, min_length=1)

    # Pool budget (backlog F1-10). Seven services share one PostgreSQL server with
    # max_connections 100. A process holds at most DB_POOL_SIZE + DB_MAX_OVERFLOW connections:
    # 7 API processes + 5 outbox relay processes (only Identity, Restaurant, Catalog,
    # Conversation and Order publish, SAD 6.3) = 12 processes x 5 = 60, which leaves headroom
    # for migrations, the init script and an administrator session.
    db_pool_size: int = Field(default=3, ge=1, le=20)
    db_max_overflow: int = Field(default=2, ge=0, le=20)
    db_pool_timeout: float = Field(default=5.0, gt=0, le=60, description="Seconds to wait")

    # Outbox relay (I1-05, `python -m platform_lib.relay`) and consumer runner (F1-16).
    outbox_poll_interval: float = Field(
        default=1.0, gt=0, le=60, description="OUTBOX_POLL_INTERVAL: seconds between idle polls"
    )
    outbox_batch_size: int = Field(
        default=100, ge=1, le=1000, description="OUTBOX_BATCH_SIZE: rows per relay transaction"
    )
    consumer_prefetch: int = Field(
        default=10, ge=1, le=1000, description="CONSUMER_PREFETCH: unacked messages per consumer"
    )

    @model_validator(mode="after")
    def _normalize(self) -> Self:
        level = self.log_level.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"LOG_LEVEL must be a standard logging level, got {self.log_level!r}")
        object.__setattr__(self, "log_level", level)
        return self

    @property
    def max_db_connections(self) -> int:
        """Upper bound of connections one process of this service opens."""
        return self.db_pool_size + self.db_max_overflow


@lru_cache(maxsize=1)
def get_settings() -> ServiceSettings:
    """Process-wide settings, read once. Services with a subclass cache their own loader."""
    return ServiceSettings()  # type: ignore[call-arg]  # filled from the environment

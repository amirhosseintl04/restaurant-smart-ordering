"""Catalog service ASGI app (SAD 4.2, 11.3, 13.2).

`uvicorn catalog_service.api.app:app` serves the process-wide app, built on first access from
the environment (`platform_lib.settings`). Tests call `build_app` with their own settings,
engine and clock instead, so importing this module needs no environment.

The lifespan keeps the readiness broker connection and runs the outbox relay for `catalog_db`
as a supervised background task (`platform_lib.background`, F1-29); `connect_broker=False`
starts neither.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from catalog_service import config
from catalog_service.api.routes import router
from catalog_service.application.use_cases import Clock
from catalog_service.infrastructure.expiry import expiry_supervisor
from catalog_service.publish_menu import publish_menus
from platform_lib.app import create_app
from platform_lib.background import (
    BackgroundComponent,
    BrokerConnection,
    background_lifespan,
    relay_supervisor,
)
from platform_lib.db import create_engine, database_check, session_factory
from platform_lib.logs import get_logger
from platform_lib.settings import ServiceSettings, get_settings

logger = get_logger(__name__)


def utc_now() -> datetime:
    """Whole seconds, as in the contract examples."""
    return datetime.now(UTC).replace(microsecond=0)


def build_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    clock: Clock = utc_now,
    connect_broker: bool = True,
    relay: BackgroundComponent | None = None,
    configure_logs: bool = True,
    publish_on_start: bool | None = None,
    expiry_interval_s: float | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    owns_engine = engine is None
    engine = engine or create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url)
    relay = relay or relay_supervisor(settings)
    sessions = session_factory(engine)
    expiry = expiry_supervisor(
        sessions,
        clock,
        expiry_interval_s or config.expiry_interval_s(),
        enabled=connect_broker,
    )
    components: tuple[BackgroundComponent, ...] = (broker, relay, expiry) if connect_broker else ()
    publish_start = config.publish_on_start() if publish_on_start is None else publish_on_start

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with background_lifespan(*components, dispose=[engine] if owns_engine else []):
            if publish_start:
                try:
                    await publish_menus(sessions, None, clock())
                except Exception as exc:  # noqa: BLE001 - the service stays up without it
                    logger.error("publish_on_start_failed", error=f"{type(exc).__name__}: {exc}")
            yield

    app = create_app(
        settings,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker.check(),
        },
        title="Catalog Service API",
        lifespan=lifespan,
        configure_logs=configure_logs,
    )
    app.state.engine = engine
    app.state.sessions = sessions
    app.state.clock = clock
    app.state.broker = broker
    app.state.relay = relay
    app.include_router(router)
    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    # Lazy module attribute (PEP 562): `app` is built from the environment on first access.
    global _app
    if name == "app":
        if _app is None:
            _app = build_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

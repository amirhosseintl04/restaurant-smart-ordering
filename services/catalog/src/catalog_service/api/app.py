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

from catalog_service.api.routes import router
from catalog_service.application.use_cases import Clock
from platform_lib.app import create_app
from platform_lib.background import (
    BackgroundComponent,
    BrokerConnection,
    background_lifespan,
    relay_supervisor,
)
from platform_lib.db import create_engine, database_check, session_factory
from platform_lib.settings import ServiceSettings, get_settings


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
) -> FastAPI:
    settings = settings or get_settings()
    owns_engine = engine is None
    engine = engine or create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url)
    relay = relay or relay_supervisor(settings)
    components: tuple[BackgroundComponent, ...] = (broker, relay) if connect_broker else ()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with background_lifespan(*components, dispose=[engine] if owns_engine else []):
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
    app.state.sessions = session_factory(engine)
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

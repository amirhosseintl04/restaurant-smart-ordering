"""Catalog service ASGI app (SAD 4.2, 11.3, 13.2).

`uvicorn catalog_service.api.app:app` serves the process-wide app, built on first access from
the environment (`platform_lib.settings`). Tests call `build_app` with their own settings,
engine and clock instead, so importing this module needs no environment.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from catalog_service.api.routes import router
from catalog_service.application.use_cases import Clock
from catalog_service.infrastructure.broker import BrokerConnection
from platform_lib.app import create_app
from platform_lib.db import create_engine, database_check, session_factory
from platform_lib.settings import ServiceSettings, get_settings
from platform_lib.topology import broker_check


def utc_now() -> datetime:
    """Whole seconds, as in the contract examples."""
    return datetime.now(UTC).replace(microsecond=0)


def build_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    clock: Clock = utc_now,
    connect_broker: bool = True,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    owns_engine = engine is None
    engine = engine or create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if connect_broker:
            broker.start()
        try:
            yield
        finally:
            await broker.stop()
            if owns_engine:
                await engine.dispose()

    app = create_app(
        settings,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker_check(lambda: broker.connection),
        },
        title="Catalog Service API",
        lifespan=lifespan,
        configure_logs=configure_logs,
    )
    app.state.engine = engine
    app.state.sessions = session_factory(engine)
    app.state.clock = clock
    app.state.broker = broker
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

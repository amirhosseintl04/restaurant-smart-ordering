"""Analytics service ASGI app (SAD 4.2, 6.3, 7.3, 13.2).

`uvicorn analytics_service.api.app:app` serves the process-wide app, built on first access from
the environment (`platform_lib.settings`). The lifespan opens the readiness connection and runs
the `analytics.q` consumer as a background task (the Compose block runs only uvicorn), and stops
both on shutdown. The consumer shares the API engine: it handles one message at a time, so it
holds at most one of the pool's connections (F1-10).

Tests call `build_app` with their own settings and engine instead, so importing this module
needs no environment.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from analytics_service.application.handlers import build_handlers
from analytics_service.infrastructure.broker import BackgroundConsumer, BrokerConnection
from analytics_service.infrastructure.models import ProcessedEvent
from analytics_service.infrastructure.repository import SqlAggregateStore
from platform_lib.app import create_app
from platform_lib.consumer import run_consumer
from platform_lib.db import create_engine, database_check, session_factory
from platform_lib.settings import ServiceSettings, get_settings
from platform_lib.topology import broker_check


def build_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    connect_broker: bool = True,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    owns_engine = engine is None
    engine = engine or create_engine(settings)
    sessions = session_factory(engine)
    handlers = build_handlers(SqlAggregateStore)
    broker = BrokerConnection(settings.rabbitmq_url)

    async def consume(stop: asyncio.Event) -> None:
        await run_consumer(settings, sessions, ProcessedEvent, handlers, stop=stop)

    consumer = BackgroundConsumer(consume)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if connect_broker:
            broker.start()
            consumer.start()
        try:
            yield
        finally:
            await consumer.stop()
            await broker.stop()
            if owns_engine:
                await engine.dispose()

    app = create_app(
        settings,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker_check(lambda: broker.connection),
        },
        title="Analytics Service API",
        lifespan=lifespan,
        configure_logs=configure_logs,
    )
    app.state.engine = engine
    app.state.sessions = sessions
    app.state.handlers = handlers
    app.state.broker = broker
    app.state.consumer = consumer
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

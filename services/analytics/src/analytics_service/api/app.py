"""Analytics service ASGI app (SAD 4.2, 6.3, 7.3, 13.2).

`uvicorn analytics_service.api.app:app` serves the process-wide app, built on first access from
the environment (`platform_lib.settings`). The lifespan opens the readiness connection and runs
the `analytics.q` consumer as a supervised background task (`platform_lib.background`, F1-29;
the Compose block runs only uvicorn), and stops both on shutdown. The consumer has its own
one-connection engine, like Notification's (F1-37, pool budget F1-10).

Tests call `build_app` with their own settings and engine instead, so importing this module
needs no environment.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from analytics_service.application.handlers import build_handlers
from analytics_service.infrastructure.models import ProcessedEvent
from analytics_service.infrastructure.repository import SqlAggregateStore
from platform_lib.app import create_app
from platform_lib.background import (
    BackgroundComponent,
    BrokerConnection,
    ConsumerRunner,
    background_lifespan,
    consumer_supervisor,
)
from platform_lib.consumer import run_consumer
from platform_lib.db import create_engine, create_worker_engine, database_check, session_factory
from platform_lib.settings import ServiceSettings, get_settings


def build_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    consumer_engine: AsyncEngine | None = None,
    connect_broker: bool = True,
    runner: ConsumerRunner = run_consumer,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    owned: list[AsyncEngine] = []
    if engine is None:
        engine = create_engine(settings)
        owned.append(engine)
    if consumer_engine is None:
        # The consumer handles one message at a time: one connection (pool budget, F1-10).
        consumer_engine = create_worker_engine(settings)
        owned.append(consumer_engine)
    sessions = session_factory(engine)
    handlers = build_handlers(SqlAggregateStore)
    broker = BrokerConnection(settings.rabbitmq_url)
    consumer = consumer_supervisor(
        settings, session_factory(consumer_engine), ProcessedEvent, handlers, runner=runner
    )
    components: tuple[BackgroundComponent, ...] = (broker, consumer) if connect_broker else ()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with background_lifespan(*components, dispose=owned):
            yield

    app = create_app(
        settings,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker.check(),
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

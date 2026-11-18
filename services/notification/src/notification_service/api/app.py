"""Notification service ASGI app (SAD 4.2, 5.2, 13.2).

Notification receives no synchronous business requests (SAD 5.1); its HTTP surface is the
health checks of `contracts/openapi/notification.yaml`. The lifespan starts the consumer of
`notification.q` as a background task and stops it cleanly on shutdown.

`uvicorn notification_service.api.app:app` serves the process-wide app, built on first access
from the environment (`platform_lib.settings`). Tests call `build_app` with their own settings
and engine instead, so importing this module needs no environment.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from notification_service.application.handlers import order_event_handlers
from notification_service.infrastructure.broker import BrokerConnection
from notification_service.infrastructure.consumer import ConsumerWorker, Runner
from notification_service.infrastructure.models import ProcessedEvent
from platform_lib.app import create_app
from platform_lib.consumer import run_consumer
from platform_lib.db import create_engine, database_check, session_factory
from platform_lib.settings import ServiceSettings, get_settings
from platform_lib.topology import broker_check


def build_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    consumer_engine: AsyncEngine | None = None,
    connect_broker: bool = True,
    run_consumer_task: bool = True,
    runner: Runner = run_consumer,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    owned: list[AsyncEngine] = []
    if engine is None:
        engine = create_engine(settings)
        owned.append(engine)
    if consumer_engine is None:
        # The consumer handles one message at a time: one connection (pool budget, F1-10).
        consumer_engine = create_engine(settings, pool_size=1, max_overflow=0)
        owned.append(consumer_engine)
    broker = BrokerConnection(settings.rabbitmq_url)
    consumer = ConsumerWorker(
        settings,
        session_factory(consumer_engine),
        ProcessedEvent,
        order_event_handlers(),
        runner=runner,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if connect_broker:
            broker.start()
        if run_consumer_task:
            consumer.start()
        try:
            yield
        finally:
            await consumer.stop()
            await broker.stop()
            for owned_engine in owned:
                await owned_engine.dispose()

    app = create_app(
        settings,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker_check(lambda: broker.connection),
        },
        title="Notification Service API",
        lifespan=lifespan,
        configure_logs=configure_logs,
    )
    app.state.engine = engine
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

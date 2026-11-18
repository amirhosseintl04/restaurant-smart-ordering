"""FastAPI entry point of the Restaurant service (SAD 11.1, 13.2).

Iteration 1 serves the health endpoints only (`contracts/openapi/restaurant.yaml`); the admin
endpoints of SAD 11.2 come later. Uvicorn loads `restaurant_service.api.app:app`.

`app` is built on first access instead of at import time, so tests can import this module and
build their own app from `create_restaurant_app` without the process environment.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from platform_lib.app import create_app
from platform_lib.db import create_engine, database_check
from platform_lib.settings import ServiceSettings
from platform_lib.topology import broker_check
from restaurant_service import __version__
from restaurant_service.infrastructure.broker import BrokerConnection, Connect


def create_restaurant_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    broker_connect: Connect | None = None,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or ServiceSettings()  # type: ignore[call-arg]  # from the environment
    engine = engine or create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url, broker_connect)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await broker.start()
        try:
            yield
        finally:
            await broker.stop()
            await engine.dispose()

    app = create_app(
        settings,
        title="Restaurant Service API",
        version=__version__,
        lifespan=lifespan,
        configure_logs=configure_logs,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker_check(lambda: broker.connection),
        },
    )
    app.state.engine = engine
    app.state.broker = broker
    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    global _app
    if name == "app":
        if _app is None:
            _app = create_restaurant_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

"""FastAPI entry point of the Restaurant service (SAD 11.1, 13.2).

Iteration 1 serves the health endpoints only (`contracts/openapi/restaurant.yaml`); the admin
endpoints of SAD 11.2 come later. Uvicorn loads `restaurant_service.api.app:app`.

The lifespan keeps the readiness broker connection and runs the outbox relay for
`restaurant_db` as a supervised background task (`platform_lib.background`, F1-29).

`app` is built on first access instead of at import time, so tests can import this module and
build their own app from `create_restaurant_app` without the process environment.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from platform_lib.app import create_app
from platform_lib.background import (
    BackgroundComponent,
    BrokerConnection,
    Connect,
    background_lifespan,
    relay_supervisor,
)
from platform_lib.db import create_engine, database_check
from platform_lib.settings import ServiceSettings
from platform_lib.topology import connect
from restaurant_service import __version__


def create_restaurant_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    broker_connect: Connect = connect,
    relay: BackgroundComponent | None = None,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or ServiceSettings()  # type: ignore[call-arg]  # from the environment
    engine = engine or create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url, connect=broker_connect)
    relay = relay or relay_supervisor(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with background_lifespan(broker, relay, dispose=[engine]):
            yield

    app = create_app(
        settings,
        title="Restaurant Service API",
        version=__version__,
        lifespan=lifespan,
        configure_logs=configure_logs,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker.check(),
        },
    )
    app.state.engine = engine
    app.state.broker = broker
    app.state.relay = relay
    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    global _app
    if name == "app":
        if _app is None:
            _app = create_restaurant_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

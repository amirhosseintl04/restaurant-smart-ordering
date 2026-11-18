"""Identity service ASGI app (SAD 4.2, 13.2).

`build_app` wires the platform factory (`create_app`) with this service's database, broker
connection and routes. The lifespan also runs the outbox relay for `identity_db` as a
supervised background task (`platform_lib.background`, F1-29). The module attribute `app`
(what uvicorn loads, see the Dockerfile) is built lazily on first access, so importing this
module needs no environment variables.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from aio_pika.abc import AbstractRobustConnection
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from identity_service import __version__
from identity_service.api.routes import router
from identity_service.infrastructure.config import get_settings
from platform_lib.app import create_app
from platform_lib.background import (
    BackgroundComponent,
    BrokerConnection,
    background_lifespan,
    relay_supervisor,
)
from platform_lib.db import create_engine, database_check, session_factory
from platform_lib.settings import ServiceSettings
from platform_lib.topology import broker_check

TITLE = "Identity Service API"


class Broker(Protocol):
    @property
    def connection(self) -> AbstractRobustConnection | None: ...

    def start(self) -> None: ...

    async def stop(self) -> None: ...


def build_app(
    settings: ServiceSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    broker: Broker | None = None,
    relay: BackgroundComponent | None = None,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    engine = engine or create_engine(settings)
    broker = broker or BrokerConnection(settings.rabbitmq_url)
    relay = relay or relay_supervisor(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with background_lifespan(broker, relay, dispose=[engine]):
            yield

    app = create_app(
        settings,
        title=TITLE,
        version=__version__,
        lifespan=lifespan,
        configure_logs=configure_logs,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker_check(lambda: broker.connection),
        },
    )
    app.state.sessions = session_factory(engine)
    app.include_router(router)
    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """PEP 562: build `app` from the environment the first time it is requested."""
    global _app
    if name == "app":
        if _app is None:
            _app = build_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

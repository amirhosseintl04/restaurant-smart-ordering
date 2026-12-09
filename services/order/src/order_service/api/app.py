"""Order service ASGI app (SAD 4.2, 6.3, 7.3, 11.3, 13.2).

`uvicorn order_service.api.app:app` serves the process-wide app, built on first access from
the environment (`platform_lib.settings`). Tests call `build_app` with their own settings,
engines, Catalog quoter and clock instead, so importing this module needs no environment.

The lifespan keeps the readiness broker connection, runs the outbox relay of `order_db` and
the `order.q` consumer (`restaurant.*`) as supervised background tasks
(`platform_lib.background`, F1-29), and closes the Catalog HTTP client. The consumer has its
own one-connection engine (pool budget F1-10); the relay opens its own.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncEngine

from order_service.api.routes import internal, public
from order_service.application.handlers import build_handlers
from order_service.application.ports import PriceQuoter
from order_service.application.use_cases import Clock, OrderService
from order_service.infrastructure.catalog import CATALOG_TIMEOUT_S, HttpPriceQuoter
from order_service.infrastructure.models import ProcessedEvent
from order_service.infrastructure.repository import SqlTenantStatusStore
from order_service.infrastructure.unit_of_work import SqlUnitOfWork
from platform_lib.app import create_app
from platform_lib.background import (
    BackgroundComponent,
    BrokerConnection,
    ConsumerRunner,
    background_lifespan,
    consumer_supervisor,
    relay_supervisor,
)
from platform_lib.consumer import run_consumer
from platform_lib.db import create_engine, create_worker_engine, database_check, session_factory
from platform_lib.http_client import internal_client
from platform_lib.settings import ServiceSettings


class OrderSettings(ServiceSettings):
    catalog_base_url: str | None = Field(
        default=None, description="CATALOG_BASE_URL, e.g. http://catalog-svc:8000 (SAD 6.1)"
    )


def utc_now() -> datetime:
    return datetime.now(UTC)


def build_app(
    settings: OrderSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    consumer_engine: AsyncEngine | None = None,
    quoter: PriceQuoter | None = None,
    clock: Clock = utc_now,
    connect_broker: bool = True,
    relay: BackgroundComponent | None = None,
    runner: ConsumerRunner = run_consumer,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or OrderSettings()  # type: ignore[call-arg]  # from the environment
    owned: list[AsyncEngine] = []
    if engine is None:
        engine = create_engine(settings)
        owned.append(engine)
    if consumer_engine is None:
        consumer_engine = create_worker_engine(settings)
        owned.append(consumer_engine)

    catalog_client: httpx.AsyncClient | None = None
    if quoter is None:
        if not settings.catalog_base_url:
            raise ValueError("CATALOG_BASE_URL is not set")
        # Internal network only (SAD 12.2): never route through a proxy from the environment.
        catalog_client = internal_client(
            settings.catalog_base_url, CATALOG_TIMEOUT_S, trust_env=False
        )
        quoter = HttpPriceQuoter(catalog_client)

    sessions = session_factory(engine)
    broker = BrokerConnection(settings.rabbitmq_url)
    relay = relay or relay_supervisor(settings)
    consumer = consumer_supervisor(
        settings,
        session_factory(consumer_engine),
        ProcessedEvent,
        build_handlers(SqlTenantStatusStore),
        runner=runner,
    )
    components: tuple[BackgroundComponent, ...] = (
        (broker, relay, consumer) if connect_broker else ()
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with background_lifespan(*components, dispose=owned):
                yield
        finally:
            if catalog_client is not None:
                await catalog_client.aclose()

    app = create_app(
        settings,
        readiness_checks={"database": database_check(engine), "broker": broker.check()},
        title="Order Service API",
        lifespan=lifespan,
        configure_logs=configure_logs,
    )
    app.state.engine = engine
    app.state.sessions = sessions
    app.state.order_service = OrderService(
        lambda: SqlUnitOfWork(sessions),
        quoter,
        producer=settings.service_name,
        clock=clock,
    )
    app.state.broker = broker
    app.state.relay = relay
    app.state.consumer = consumer
    app.include_router(internal)
    app.include_router(public)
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

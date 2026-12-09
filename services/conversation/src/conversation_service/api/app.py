"""Conversation service ASGI app (SAD 4.2, 9.1, 13.2).

`uvicorn conversation_service.api.app:app` serves the process-wide app, built on first access
from the environment. Tests call `build_app` with their own settings, engine and Order
transport (`httpx.MockTransport`), so importing this module needs no environment.

The lifespan keeps the readiness broker connection and runs the outbox relay for
`conversation_db` as a supervised background task (`platform_lib.background`, F1-29);
`connect_broker=False` starts neither. The Order client is closed on shutdown.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from conversation_service.api.routes import router
from conversation_service.api.settings import ConversationSettings, get_conversation_settings
from conversation_service.application.suggestions import MenuReader, SuggestionService
from conversation_service.infrastructure.order_client import ORDER_TIMEOUT_S, HttpOrderGateway
from conversation_service.infrastructure.repository import IdFactory, SqlConversationStore, new_id
from conversation_service.infrastructure.suggestion_repository import SqlSuggestionStore
from platform_lib.app import create_app
from platform_lib.background import (
    BackgroundComponent,
    BrokerConnection,
    background_lifespan,
    relay_supervisor,
)
from platform_lib.db import create_engine, database_check, session_factory
from platform_lib.http_client import internal_client


def build_app(
    settings: ConversationSettings | None = None,
    *,
    engine: AsyncEngine | None = None,
    order_transport: httpx.AsyncBaseTransport | None = None,
    id_factory: IdFactory = new_id,
    connect_broker: bool = True,
    relay: BackgroundComponent | None = None,
    menu_reader: MenuReader | None = None,
    configure_logs: bool = True,
) -> FastAPI:
    settings = settings or get_conversation_settings()
    owns_engine = engine is None
    engine = engine or create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url)
    relay = relay or relay_supervisor(settings)
    components: tuple[BackgroundComponent, ...] = (broker, relay) if connect_broker else ()
    order_client = internal_client(
        settings.order_base_url, ORDER_TIMEOUT_S, transport=order_transport
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with background_lifespan(*components, dispose=[engine] if owns_engine else []):
                yield
        finally:
            await order_client.aclose()

    app = create_app(
        settings,
        readiness_checks={
            "database": database_check(engine),
            "broker": broker.check(),
        },
        title="Conversation Service API",
        lifespan=lifespan,
        configure_logs=configure_logs,
    )
    app.state.engine = engine
    app.state.store = SqlConversationStore(session_factory(engine), id_factory)
    app.state.orders = HttpOrderGateway(order_client)
    # Without a `MenuReader` the post-order suggestion step is skipped (SAD 9.4); the pipeline
    # task wires the SQL reader of the menu projection.
    app.state.suggestions = SuggestionService(
        SqlSuggestionStore(session_factory(engine)), app.state.orders, id_factory, menu_reader
    )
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

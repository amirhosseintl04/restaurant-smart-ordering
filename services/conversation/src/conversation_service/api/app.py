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
from conversation_service.application.extraction import Extractor
from conversation_service.application.llm_ports import EmbeddingProvider
from conversation_service.application.pipeline import ChatPipeline
from conversation_service.application.retrieval import HybridRetriever, MenuRetriever
from conversation_service.application.suggestions import MenuReader, SuggestionService
from conversation_service.infrastructure.catalog_client import (
    HttpCatalogSnapshot,
    build_catalog_client,
)
from conversation_service.infrastructure.llm.factory import (
    build_embedding_provider,
    build_extractor,
)
from conversation_service.infrastructure.menu_reader import SqlMenuReader
from conversation_service.infrastructure.models import ProcessedEvent
from conversation_service.infrastructure.order_client import ORDER_TIMEOUT_S, HttpOrderGateway
from conversation_service.infrastructure.projection_consumer import (
    RebuildOnStart,
    projection_event_handlers,
)
from conversation_service.infrastructure.projection_repository import sql_unit_of_work
from conversation_service.infrastructure.repository import IdFactory, SqlConversationStore, new_id
from conversation_service.infrastructure.retrieval_repository import SqlRetrievalRepository
from conversation_service.infrastructure.suggestion_repository import SqlSuggestionStore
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
    embedder: EmbeddingProvider | None = None,
    catalog_transport: httpx.AsyncBaseTransport | None = None,
    consumer_engine: AsyncEngine | None = None,
    run_consumer_task: bool = True,
    runner: ConsumerRunner = run_consumer,
    retriever: MenuRetriever | None = None,
    extractor: Extractor | None = None,
) -> FastAPI:
    settings = settings or get_conversation_settings()
    owns_engine = engine is None
    engine = engine or create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url)
    relay = relay or relay_supervisor(settings)
    embedder = embedder or build_embedding_provider(settings)
    owned_engines: list[AsyncEngine] = [engine] if owns_engine else []
    components: list[BackgroundComponent] = [broker, relay] if connect_broker else []
    if run_consumer_task and (consumer_engine is not None or settings.rabbitmq_url):
        # Catalog events fill the menu projection (SAD 6.3, 8.3); one message at a time.
        if consumer_engine is None:
            consumer_engine = create_worker_engine(settings)
            owned_engines.append(consumer_engine)
        components.append(
            consumer_supervisor(
                settings,
                session_factory(consumer_engine),
                ProcessedEvent,
                projection_event_handlers(embedder),
                runner=runner,
            )
        )
    catalog_client = build_catalog_client(settings.catalog_base_url, catalog_transport)
    if settings.conversation_rebuild_on_start:
        # Background, so readiness never waits for Catalog or the embedding provider.
        components.append(
            RebuildOnStart(
                settings.rebuild_tenants,
                HttpCatalogSnapshot(catalog_client),
                sql_unit_of_work(session_factory(engine)),
                embedder,
            )
        )
    order_client = internal_client(
        settings.order_base_url, ORDER_TIMEOUT_S, transport=order_transport
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with background_lifespan(*components, dispose=owned_engines):
                yield
        finally:
            await order_client.aclose()
            await catalog_client.aclose()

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
    sessions = session_factory(engine)
    menu_reader = menu_reader or SqlMenuReader(sessions)
    app.state.suggestions = SuggestionService(
        SqlSuggestionStore(sessions), app.state.orders, id_factory, menu_reader
    )
    search = SqlRetrievalRepository(sessions)
    app.state.pipeline = ChatPipeline(
        retriever or HybridRetriever(search, search, embedder),
        extractor or build_extractor(settings),
        app.state.orders,
        app.state.store,
        app.state.suggestions,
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

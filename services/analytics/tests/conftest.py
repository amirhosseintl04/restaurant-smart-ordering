"""Fixtures: a SQLite database migrated with the real Alembic revisions, contract examples.

Test modules cannot import this file (ADR-14, importlib mode), so helpers are fixtures.
"""

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import pool, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from analytics_service.api.app import build_app
from analytics_service.application.handlers import build_handlers
from analytics_service.infrastructure.models import DailySales, EventCounter, ProcessedEvent
from analytics_service.infrastructure.repository import SqlAggregateStore
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import EventHandler
from platform_lib.settings import ServiceSettings

SERVICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_DIR.parents[1]
EXAMPLES_DIR = REPO_ROOT / "contracts" / "events" / "examples"


def alembic_config(database_url: str) -> Config:
    config = Config(str(SERVICE_DIR / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'analytics.db').as_posix()}"
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def engine(database_url: str) -> Iterator[AsyncEngine]:
    # NullPool: each test step runs its own event loop (asyncio.run).
    engine = create_async_engine(database_url, poolclass=pool.NullPool)
    yield engine
    asyncio.run(engine.dispose())


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def handlers() -> dict[str, EventHandler]:
    return build_handlers(SqlAggregateStore)


@pytest.fixture
def make_event() -> Callable[..., EventEnvelope]:
    """The contract example of an event type with a fresh `event_id`, plus overrides."""

    def make(event_type: str, *, data: dict[str, Any] | None = None, **fields: Any):
        path = EXAMPLES_DIR / f"{event_type}.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["event_id"] = str(uuid.uuid4())
        if data is not None:
            document["data"] = {**document["data"], **data}
        document.update(fields)
        return EventEnvelope.model_validate(document)

    return make


class Tables:
    """Reads the aggregate tables back as plain dictionaries."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    def _rows(self, statement: Any) -> list[Any]:
        async def main() -> list[Any]:
            async with self._engine.connect() as connection:
                return list(await connection.execute(statement))

        return asyncio.run(main())

    def counters(self) -> dict[tuple[str, date, str], int]:
        rows = self._rows(select(EventCounter))
        return {(r.tenant_id, r.day, r.event_type): r.count for r in rows}

    def sales(self) -> dict[tuple[str, date], tuple[int, int]]:
        rows = self._rows(select(DailySales))
        return {(r.tenant_id, r.day): (r.orders, r.revenue) for r in rows}

    def processed(self) -> set[uuid.UUID]:
        return {r.event_id for r in self._rows(select(ProcessedEvent.event_id))}


@pytest.fixture
def tables(engine: AsyncEngine) -> Tables:
    return Tables(engine)


@pytest.fixture
def client(engine: AsyncEngine) -> Iterator[TestClient]:
    settings = ServiceSettings(service_name="analytics-service", database_url="sqlite://")
    app = build_app(
        settings, engine=engine, consumer_engine=engine, connect_broker=False, configure_logs=False
    )
    with TestClient(app) as test_client:
        yield test_client

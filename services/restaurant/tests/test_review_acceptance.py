"""Review acceptance tests for I1-07 (SAD 6.3, 7.1, 13.2; skeleton criteria in docs/backlog.md)."""

import asyncio
import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from platform_lib.context import bound_context
from platform_lib.db import create_engine, session_factory
from platform_lib.logs import configure_logging
from platform_lib.settings import ServiceSettings
from restaurant_service.application.register_restaurant import register_restaurant
from restaurant_service.infrastructure.models import Base, Outbox


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[async_sessionmaker[AsyncSession]]:
    settings = ServiceSettings(
        service_name="restaurant-service",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'review.db').as_posix()}",
    )
    engine = create_engine(settings)

    async def create_tables() -> None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(create_tables())
    yield session_factory(engine)
    asyncio.run(engine.dispose())


@pytest.fixture
def log_lines() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    stream = io.StringIO()
    configure_logging("restaurant-service", stream=stream)
    yield stream
    root.handlers[:], level = saved
    root.setLevel(level)


def _registered_lines(stream: io.StringIO) -> list[dict]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    return [line for line in lines if line.get("event") == "restaurant_registered"]


async def _outbox(sessions: async_sessionmaker[AsyncSession]) -> list[Outbox]:
    async with sessions() as session:
        return list(await session.scalars(select(Outbox)))


def test_request_correlation_id_reaches_event_and_log(sessions, log_lines) -> None:
    async def run() -> None:
        with bound_context(correlation_id="c-review-7"):
            await register_restaurant(sessions, name="Naranj", plan="basic")

    asyncio.run(run())
    [row] = asyncio.run(_outbox(sessions))
    assert row.correlation_id == row.payload["correlation_id"] == "c-review-7"
    [line] = _registered_lines(log_lines)
    assert line["correlation_id"] == "c-review-7"
    assert line["event_id"] == row.payload["event_id"]


@pytest.mark.xfail(
    strict=True,
    reason="review finding: the log line does not bind the event's correlation_id (SAD 13.2)",
)
def test_log_line_carries_the_event_correlation_id_outside_a_request(sessions, log_lines) -> None:
    asyncio.run(register_restaurant(sessions, name="Naranj", plan="basic", correlation_id="c-x"))
    [line] = _registered_lines(log_lines)
    assert line["correlation_id"] == "c-x"

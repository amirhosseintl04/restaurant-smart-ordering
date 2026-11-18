"""Fixtures: SQLite migrated with the real Alembic revisions, JSON log capture, test client."""

import asyncio
import io
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from notification_service.api.app import build_app
from platform_lib.db import session_factory
from platform_lib.logs import configure_logging
from platform_lib.settings import ServiceSettings

SERVICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_DIR.parents[1]
EXAMPLES = REPO_ROOT / "contracts" / "events" / "examples"
SERVICE_NAME = "notification-service"


def alembic_config(database_url: str) -> Config:
    config = Config(str(SERVICE_DIR / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


def example_envelope(event_type: str) -> dict[str, Any]:
    return json.loads((EXAMPLES / f"{event_type}.json").read_text(encoding="utf-8"))


@pytest.fixture
def example() -> Callable[[str], dict[str, Any]]:
    """A fresh copy of `contracts/events/examples/<event_type>.json` per call."""
    return example_envelope


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'notification.db').as_posix()}"
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def engine(database_url: str) -> Iterator[AsyncEngine]:
    # NullPool: tests use several event loops (asyncio.run, the TestClient's loop).
    engine = create_async_engine(database_url, poolclass=pool.NullPool)
    yield engine
    asyncio.run(engine.dispose())


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker:
    return session_factory(engine)


class LogCapture:
    def __init__(self) -> None:
        self.stream = io.StringIO()

    def lines(self, event: str | None = None) -> list[dict[str, Any]]:
        records = [json.loads(line) for line in self.stream.getvalue().splitlines() if line]
        return [r for r in records if event is None or r.get("event") == event]


@pytest.fixture
def logs() -> LogCapture:
    capture = LogCapture()
    configure_logging(SERVICE_NAME, "INFO", stream=capture.stream)
    return capture


def make_settings(**overrides: Any) -> ServiceSettings:
    values: dict[str, Any] = {"service_name": SERVICE_NAME, "database_url": "sqlite://"}
    return ServiceSettings(**(values | overrides))


@pytest.fixture
def client(engine: AsyncEngine) -> Iterator[TestClient]:
    app = build_app(
        make_settings(),
        engine=engine,
        consumer_engine=engine,
        connect_broker=False,
        run_consumer_task=False,
        configure_logs=False,
    )
    with TestClient(app) as test_client:
        yield test_client

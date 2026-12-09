"""Fixtures: a SQLite database migrated with the real Alembic revision and a Catalog mocked at
the HTTP level (`httpx.MockTransport`) behind the real `HttpPriceQuoter`.

Test modules cannot import this file (ADR-14, importlib mode), so helpers are fixtures.
"""

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, pool, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from order_service.api.app import OrderSettings, build_app
from order_service.infrastructure.catalog import HttpPriceQuoter
from platform_lib.envelope import EventEnvelope

SERVICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_DIR.parents[1]
EVENTS_DIR = REPO_ROOT / "contracts" / "events"
TENANT = "rest_42"
OTHER_TENANT = "rest_99"
T0 = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)

# Seed of Catalog's rest_42 (catalog migration 0002) plus an unavailable item.
MENU: dict[str, dict[str, dict[str, Any]]] = {
    TENANT: {
        "p_12": {
            "name": "همبرگر مرغ",
            "is_available": True,
            "list_price": 185000,
            "unit_price": 185000,
        },
        "p_31": {
            "name": "نوشابه خانواده",
            "is_available": True,
            "list_price": 40000,
            "unit_price": 40000,
        },
        "p_44": {
            "name": "سیب‌زمینی سرخ‌کرده",
            "is_available": True,
            "list_price": 60000,
            "unit_price": 48000,
        },
        "p_50": {
            "name": "پیتزا",
            "is_available": False,
            "list_price": 300000,
            "unit_price": 300000,
        },
    },
    OTHER_TENANT: {
        "p_12": {"name": "پیتزا", "is_available": True, "list_price": 999000, "unit_price": 999000},
    },
}


def alembic_config(database_url: str) -> Config:
    config = Config(str(SERVICE_DIR / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'order.db').as_posix()}"
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def engine(database_url: str) -> Iterator[AsyncEngine]:
    # NullPool: the test reads on its own event loop, the TestClient serves on another.
    engine = create_async_engine(database_url, poolclass=pool.NullPool)

    # Enforce foreign keys like PostgreSQL does (SQLite ignores them by default).
    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    yield engine
    asyncio.run(engine.dispose())


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


@dataclass
class FakeCatalog:
    """Answers `POST /internal/catalog/price-quote` like Catalog; `mode` simulates failures."""

    menu: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=lambda: json.loads(json.dumps(MENU))
    )
    mode: str = "ok"  # ok | slow | down | error | garbage
    requests: list[httpx.Request] = field(default_factory=list)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.mode == "slow":
            await asyncio.sleep(1)
        if self.mode == "down":
            raise httpx.ConnectError("connection refused", request=request)
        if self.mode == "error":
            return httpx.Response(500, json={"title": "boom"})
        if self.mode == "garbage":
            return httpx.Response(200, json={"items": "nope"})
        assert request.url.path == "/internal/catalog/price-quote"
        tenant = request.headers["X-Tenant-Id"]
        menu = self.menu.get(tenant, {})
        items, unknown = [], []
        for item in json.loads(request.content)["items"]:
            pid = item["product_id"]
            if pid in menu:
                items.append({"product_id": pid, "promotion": None, **menu[pid]})
            else:
                unknown.append(pid)
        return httpx.Response(
            200,
            json={
                "currency": "IRT",
                "quoted_at": "2026-11-18T10:00:00Z",
                "items": items,
                "unknown_items": unknown,
            },
        )

    def payloads(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


@pytest.fixture
def catalog() -> FakeCatalog:
    return FakeCatalog()


class StepClock:
    """Each call is one second later, so list order and `updated_at` are deterministic."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        value = self.now
        self.now += timedelta(seconds=1)
        return value


def make_app(engine: AsyncEngine, catalog: FakeCatalog, timeout_s: float = 0.2):
    settings = OrderSettings(service_name="order-service", database_url="sqlite://")
    client = httpx.AsyncClient(
        base_url="http://catalog-svc:8000", transport=httpx.MockTransport(catalog.handle)
    )
    return build_app(
        settings,
        engine=engine,
        consumer_engine=engine,
        quoter=HttpPriceQuoter(client, timeout_s=timeout_s),
        clock=StepClock(),
        connect_broker=False,
        configure_logs=False,
    )


@pytest.fixture
def client(engine: AsyncEngine, catalog: FakeCatalog) -> Iterator[TestClient]:
    with TestClient(make_app(engine, catalog)) as test_client:
        yield test_client


@pytest.fixture
def run() -> Callable[[Any], Any]:
    return asyncio.run


@pytest.fixture
def rows(sessions: async_sessionmaker) -> Callable[[type], list[Any]]:
    """All rows of a model, read on a fresh loop."""

    def read(model: type) -> list[Any]:
        async def main() -> list[Any]:
            async with sessions() as session:
                return list(await session.scalars(select(model)))

        return asyncio.run(main())

    return read


@pytest.fixture
def restaurant_event() -> Callable[..., EventEnvelope]:
    """A `restaurant.*` event from the contract example, with overrides."""

    def make(event_type: str, *, tenant: str = TENANT, occurred_at: datetime = T0, **data: Any):
        document = json.loads((EVENTS_DIR / "examples" / f"{event_type}.json").read_text("utf-8"))
        document["event_id"] = str(uuid.uuid4())
        document["tenant_id"] = tenant
        document["occurred_at"] = occurred_at.isoformat().replace("+00:00", "Z")
        document["data"] = {**document["data"], "restaurant_id": tenant, **data}
        return EventEnvelope.model_validate(document)

    return make

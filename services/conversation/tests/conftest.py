"""Fixtures: a SQLite database migrated with the real Alembic revisions and a fake Order.

Order is replaced by an `httpx.MockTransport`; `FakeOrder` records every request it receives
and answers like Order's `POST /internal/orders`, including the idempotent replay (200 with
the first order) for a repeated `Idempotency-Key`.
"""

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from conversation_service.api.app import build_app
from conversation_service.api.settings import ConversationSettings

SERVICE_DIR = Path(__file__).resolve().parents[1]
TENANT = "rest_42"
ORDER_BASE_URL = "http://order-svc:8000"

NAMES = {"p_12": "همبرگر مرغ", "p_31": "نوشابه خانواده"}
PRICES = {"p_12": 185000, "p_31": 40000}


def alembic_config(database_url: str) -> Config:
    config = Config(str(SERVICE_DIR / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'conversation.db').as_posix()}"
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def engine(database_url: str) -> Iterator[AsyncEngine]:
    engine = create_async_engine(database_url, poolclass=pool.NullPool)
    yield engine
    asyncio.run(engine.dispose())


class FakeOrder:
    """Order's create endpoint; `respond` overrides the answer for every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.orders: dict[str, dict] = {}
        self.respond: Callable[[httpx.Request], httpx.Response] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.respond is not None:
            return self.respond(request)
        key = request.headers["Idempotency-Key"]
        if key in self.orders:
            return httpx.Response(200, json=self.orders[key])
        body = json.loads(request.content)
        items = [
            {
                "product_id": line["product_id"],
                "name": NAMES[line["product_id"]],
                "qty": line["qty"],
                "unit_price": PRICES[line["product_id"]],
            }
            for line in body["items"]
        ]
        order = {
            "order_id": f"ord_{len(self.orders) + 501}",
            "status": "CREATED",
            "items": items,
            "total": sum(i["qty"] * i["unit_price"] for i in items),
            "currency": "IRT",
            "customer_ref": body["customer_ref"],
            "customer_id": None,
            "created_at": "2026-11-18T10:00:00Z",
            "updated_at": "2026-11-18T10:00:00Z",
        }
        self.orders[key] = order
        return httpx.Response(201, json=order)


@pytest.fixture
def fake_order() -> FakeOrder:
    return FakeOrder()


def make_client(engine: AsyncEngine, fake_order: FakeOrder) -> TestClient:
    settings = ConversationSettings(
        service_name="conversation-service",
        database_url="sqlite://",
        order_base_url=ORDER_BASE_URL,
    )
    app = build_app(
        settings,
        engine=engine,
        order_transport=httpx.MockTransport(fake_order),
        connect_broker=False,
        configure_logs=False,
    )
    return TestClient(app)


@pytest.fixture
def client(engine: AsyncEngine, fake_order: FakeOrder) -> Iterator[TestClient]:
    with make_client(engine, fake_order) as test_client:
        yield test_client

"""Fixtures: a SQLite database migrated with the real Alembic revisions (baseline + seed)."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import insert, pool
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from catalog_service.api.app import build_app
from catalog_service.infrastructure.models import (
    Category,
    ComplementRule,
    ItemAlias,
    MenuItemRow,
    PromotionRow,
)
from platform_lib.settings import ServiceSettings

SERVICE_DIR = Path(__file__).resolve().parents[1]
FIXED_NOW = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)
OTHER_TENANT = "rest_99"


def alembic_config(database_url: str) -> Config:
    config = Config(str(SERVICE_DIR / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'catalog.db').as_posix()}"
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def engine(database_url: str) -> Iterator[AsyncEngine]:
    # NullPool: the test inserts rows on one event loop and the TestClient serves on another.
    engine = create_async_engine(database_url, poolclass=pool.NullPool)
    yield engine
    asyncio.run(engine.dispose())


def insert_rows(engine: AsyncEngine, rows: list[tuple[type, list[dict]]]) -> None:
    async def main() -> None:
        async with engine.begin() as connection:
            for model, values in rows:
                await connection.execute(insert(model), values)

    asyncio.run(main())


@pytest.fixture
def other_tenant(engine: AsyncEngine) -> str:
    """A second tenant reusing the product IDs of rest_42 with other names and prices."""
    t = OTHER_TENANT
    insert_rows(
        engine,
        [
            (Category, [{"tenant_id": t, "category_id": "c_x", "name": "دیگر"}]),
            (
                MenuItemRow,
                [
                    {
                        "tenant_id": t,
                        "product_id": "p_12",
                        "category_id": "c_x",
                        "name": "پیتزا",
                        "description": "",
                        "price": 999000,
                        "is_available": False,
                    },
                    {
                        "tenant_id": t,
                        "product_id": "p_99",
                        "category_id": "c_x",
                        "name": "سالاد",
                        "description": "",
                        "price": 1000,
                        "is_available": True,
                    },
                ],
            ),
            (ItemAlias, [{"tenant_id": t, "product_id": "p_12", "alias": "پیتزا بزرگ"}]),
            (
                PromotionRow,
                [
                    {
                        "tenant_id": t,
                        "promotion_id": "promo_x",
                        "product_id": "p_12",
                        "discount": 50,
                        "valid_from": None,
                        "valid_until": datetime(2099, 1, 1, tzinfo=UTC),
                    }
                ],
            ),
            (
                ComplementRule,
                [
                    {
                        "tenant_id": t,
                        "product_id": "p_12",
                        "complement_product_id": "p_99",
                        "priority": 1,
                    }
                ],
            ),
        ],
    )
    return t


def make_client(engine: AsyncEngine, now: datetime = FIXED_NOW) -> TestClient:
    settings = ServiceSettings(service_name="catalog-service", database_url="sqlite://")
    app = build_app(
        settings, engine=engine, clock=lambda: now, connect_broker=False, configure_logs=False
    )
    return TestClient(app)


@pytest.fixture
def client(engine: AsyncEngine) -> Iterator[TestClient]:
    with make_client(engine) as test_client:
        yield test_client

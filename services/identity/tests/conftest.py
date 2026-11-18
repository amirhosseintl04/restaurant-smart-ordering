"""Shared fixtures: an Identity app on a temporary SQLite database with seeded customers."""

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from identity_service.api.app import build_app
from identity_service.infrastructure.models import Base, ChannelIdentityRow, CustomerRow
from platform_lib.db import create_engine
from platform_lib.settings import ServiceSettings

REGISTERED_AT = datetime(2026, 11, 13, 9, 40, 12, tzinfo=UTC)

# Same Bale user in two restaurants: a customer is a member of one tenant only (SAD 8.2).
# Ali of restaurant 42 also uses web chat and stays one customer with two channel identities.
CUSTOMERS = (
    CustomerRow(
        tenant_id="rest_42",
        customer_id="cus_9001",
        display_name="علی",
        registered_at=REGISTERED_AT,
    ),
    CustomerRow(
        tenant_id="rest_77",
        customer_id="cus_7001",
        display_name=None,
        registered_at=REGISTERED_AT,
    ),
)
IDENTITIES = (
    ChannelIdentityRow(
        tenant_id="rest_42", channel="bale", external_user_id="98123456", customer_id="cus_9001"
    ),
    ChannelIdentityRow(
        tenant_id="rest_42", channel="web", external_user_id="w-ali-1", customer_id="cus_9001"
    ),
    ChannelIdentityRow(
        tenant_id="rest_77", channel="bale", external_user_id="98123456", customer_id="cus_7001"
    ),
)


class FakeConnection:
    def __init__(self, closed: bool = False) -> None:
        self.is_closed = closed


class FakeBroker:
    """Stands in for `BrokerConnection`; no RabbitMQ in unit tests."""

    def __init__(self, connection: FakeConnection | None) -> None:
        self.connection = connection
        self.started = False
        self.closed = False

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True


async def _seed(url: str) -> None:
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with engine.begin() as connection:
        for row in (*CUSTOMERS, *IDENTITIES):
            table = type(row).__table__
            await connection.execute(
                table.insert().values({c.name: getattr(row, c.name) for c in table.columns})
            )
    await engine.dispose()


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'identity.db').as_posix()}"
    asyncio.run(_seed(url))
    return url


def make_app(database_url: str, broker: FakeBroker) -> FastAPI:
    settings = ServiceSettings(service_name="identity-service", database_url=database_url)
    engine = create_engine(settings, poolclass=NullPool)
    return build_app(settings, engine=engine, broker=broker, configure_logs=False)


@pytest.fixture
def app_factory(database_url: str) -> Callable[[FakeBroker], FastAPI]:
    return lambda broker: make_app(database_url, broker)


@pytest.fixture
def broker() -> FakeBroker:
    return FakeBroker(FakeConnection())


@pytest.fixture
def client(database_url: str, broker: FakeBroker) -> Iterator[TestClient]:
    with TestClient(make_app(database_url, broker), raise_server_exceptions=False) as test_client:
        yield test_client

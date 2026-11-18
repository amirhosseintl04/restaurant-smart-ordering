"""The Alembic baseline creates exactly the tables of the models (SAD 8.1, 8.2; ADR-10)."""

import asyncio
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from identity_service.infrastructure.models import Base

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture
def migrated_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'migrated.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    return url


def _inspect(url: str, fn):  # type: ignore[no-untyped-def]
    async def run():  # type: ignore[no-untyped-def]
        engine = create_async_engine(url)
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(fn)
        finally:
            await engine.dispose()

    return asyncio.run(run())


TENANT_TABLES = ("customers", "channel_identities", "outbox")


def test_upgrade_creates_customers_channel_identities_and_outbox(migrated_url: str) -> None:
    tables = _inspect(migrated_url, lambda c: set(inspect(c).get_table_names()))
    assert set(TENANT_TABLES) <= tables


def test_every_tenant_data_table_has_tenant_id(migrated_url: str) -> None:
    def columns(connection):  # type: ignore[no-untyped-def]
        inspector = inspect(connection)
        return {t: {c["name"] for c in inspector.get_columns(t)} for t in TENANT_TABLES}

    for table, names in _inspect(migrated_url, columns).items():
        assert "tenant_id" in names, table


def test_channel_identity_is_unique_per_tenant_and_points_to_a_customer_of_that_tenant(
    migrated_url: str,
) -> None:
    def keys(connection):  # type: ignore[no-untyped-def]
        inspector = inspect(connection)
        return (
            inspector.get_pk_constraint("channel_identities")["constrained_columns"],
            [
                (fk["constrained_columns"], fk["referred_table"], fk["referred_columns"])
                for fk in inspector.get_foreign_keys("channel_identities")
            ],
            inspector.get_pk_constraint("customers")["constrained_columns"],
        )

    identity_key, foreign_keys, customer_key = _inspect(migrated_url, keys)
    assert identity_key == ["tenant_id", "channel", "external_user_id"]
    assert foreign_keys == [
        (["tenant_id", "customer_id"], "customers", ["tenant_id", "customer_id"])
    ]
    assert customer_key == ["tenant_id", "customer_id"]


def test_migration_matches_the_models(migrated_url: str) -> None:
    diff = _inspect(
        migrated_url,
        lambda c: compare_metadata(MigrationContext.configure(c), Base.metadata),
    )
    assert diff == []


def test_downgrade_removes_everything(migrated_url: str) -> None:
    command.downgrade(Config(str(ALEMBIC_INI)), "base")
    tables = _inspect(migrated_url, lambda c: set(inspect(c).get_table_names()))
    assert tables <= {"alembic_version"}


def test_env_requires_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        command.upgrade(Config(str(ALEMBIC_INI)), "head")

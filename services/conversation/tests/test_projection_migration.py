"""`0002_menu_projection` matches the model; on PostgreSQL it also creates the vector and
trigram indexes (skipped when no PostgreSQL is reachable, so the default run stays offline).

Set `CONVERSATION_IT_DATABASE_URL` (a throw-away database with the `vector` and `pg_trgm`
extensions, e.g. the compose PostgreSQL) to run the PostgreSQL test.
"""

import asyncio
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from conversation_service.infrastructure.projection_models import MenuProjectionRow


def alembic_config(url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["database_url"] = url
    return config


def test_migration_columns_match_the_model(database_url: str) -> None:
    engine = create_engine(database_url.replace("sqlite+aiosqlite", "sqlite"))
    inspector = inspect(engine)
    columns = {c["name"]: c for c in inspector.get_columns("menu_projection")}
    table = MenuProjectionRow.__table__

    assert set(columns) == {c.name for c in table.columns}
    for column in table.columns:
        assert columns[column.name]["nullable"] == column.nullable, column.name
    assert inspector.get_pk_constraint("menu_projection")["constrained_columns"] == [
        "tenant_id",
        "product_id",
    ]
    engine.dispose()


def test_migration_downgrades_cleanly(database_url: str) -> None:
    config = alembic_config(database_url)
    command.downgrade(config, "0001")
    engine = create_engine(database_url.replace("sqlite+aiosqlite", "sqlite"))
    assert "menu_projection" not in inspect(engine).get_table_names()
    engine.dispose()


POSTGRES_URL = os.environ.get("CONVERSATION_IT_DATABASE_URL")


@pytest.mark.skipif(not POSTGRES_URL, reason="CONVERSATION_IT_DATABASE_URL is not set")
def test_postgres_has_vector_column_and_indexes() -> None:
    assert POSTGRES_URL
    dim = int(os.environ.get("EMBEDDING_DIM") or 1024)
    command.upgrade(alembic_config(POSTGRES_URL), "0002_menu_projection")
    from sqlalchemy.ext.asyncio import create_async_engine

    from platform_lib.db import async_database_url

    async def inspect_db() -> tuple[str, list[str]]:
        engine = create_async_engine(async_database_url(POSTGRES_URL))
        try:
            async with engine.connect() as conn:
                column = await conn.scalar(
                    text(
                        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                        "WHERE attrelid = 'menu_projection'::regclass AND attname = 'embedding'"
                    )
                )
                indexes = (
                    await conn.scalars(
                        text("SELECT indexdef FROM pg_indexes WHERE tablename = 'menu_projection'")
                    )
                ).all()
                return column, list(indexes)
        finally:
            await engine.dispose()

    column, indexes = asyncio.run(inspect_db())
    command.downgrade(alembic_config(POSTGRES_URL), "0001")
    assert column == f"vector({dim})"
    assert any("hnsw" in i and "vector_cosine_ops" in i for i in indexes)
    assert any("gin" in i and "gin_trgm_ops" in i for i in indexes)

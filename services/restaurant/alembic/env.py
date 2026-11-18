"""Async Alembic environment of the Restaurant service (restaurant_db, SAD 8.1).

The URL is read from `DATABASE_URL` (a plain `postgresql://` URL is switched to asyncpg). A
caller may set `sqlalchemy.url` on the Alembic config instead, which the tests do.

Migration logs use the platform JSON format (SAD 13.2), so the container log stays one JSON
object per line from `alembic upgrade head` through uvicorn.
"""

import asyncio
import os

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from platform_lib.db import async_database_url
from platform_lib.logs import configure_logging
from restaurant_service.infrastructure.models import Base

config = context.config
if config.attributes.get("configure_logger", True):
    configure_logging(
        os.environ.get("SERVICE_NAME", "restaurant-service"), os.environ.get("LOG_LEVEL") or "INFO"
    )

target_metadata = Base.metadata


def _database_url() -> str:
    url = config.get_main_option("sqlalchemy.url") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return async_database_url(url)


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_database_url())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_sync)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())

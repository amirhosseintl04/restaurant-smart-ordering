"""Async SQLAlchemy engine with the per-service pool budget (backlog F1-10, SAD 8.1).

Each service owns one database on the shared PostgreSQL server; the engine caps the
connections a process can open at `DB_POOL_SIZE + DB_MAX_OVERFLOW`.
"""

from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from platform_lib.settings import ServiceSettings


def async_database_url(url: str) -> str:
    """Use the asyncpg driver for a plain `postgresql://` or `postgres://` URL."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url.removeprefix("postgres://")
    parsed = make_url(url)
    if parsed.drivername != "postgresql":
        return url
    return parsed.set(drivername="postgresql+asyncpg").render_as_string(hide_password=False)


def create_engine(settings: ServiceSettings, **kwargs: object) -> AsyncEngine:
    if not settings.database_url:
        raise ValueError("DATABASE_URL is not set")
    url = async_database_url(settings.database_url)
    options: dict[str, object] = {"pool_pre_ping": True}
    if not make_url(url).get_backend_name() == "sqlite":
        options |= {
            "pool_size": settings.db_pool_size,
            "max_overflow": settings.db_max_overflow,
            "pool_timeout": settings.db_pool_timeout,
        }
    options |= kwargs
    return create_async_engine(url, **options)


def create_worker_engine(settings: ServiceSettings, **kwargs: object) -> AsyncEngine:
    """One-connection engine for a worker that runs one transaction at a time (F1-10).

    The outbox relay and the consumer runner use it, so each holds at most one connection
    beside the API pool. SQLite (unit tests) keeps its default pool.
    """
    if (
        settings.database_url
        and make_url(async_database_url(settings.database_url)).get_backend_name() == "sqlite"
    ):
        return create_engine(settings, **kwargs)
    return create_engine(settings, **({"pool_size": 1, "max_overflow": 0} | kwargs))


def session_factory(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


def database_check(engine: AsyncEngine) -> Callable[[], Awaitable[bool]]:
    """Readiness check: `SELECT 1` on the service database."""

    async def check() -> bool:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return True

    return check

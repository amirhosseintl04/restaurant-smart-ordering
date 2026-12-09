"""SQL retrieval against PostgreSQL with pgvector and pg_trgm (SAD 9.1, 8.2, 10.3).

Set `CONVERSATION_IT_DATABASE_URL` (a migrated `conversation_db`, e.g. the compose
PostgreSQL) to run these; they are skipped otherwise.
"""

import asyncio
import functools
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, pool
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from conversation_service.application.retrieval import HybridRetriever
from conversation_service.domain.menu_projection import (
    ItemFacts,
    ProjectedItem,
    source_hash,
    with_availability,
    with_item_facts,
)
from conversation_service.infrastructure.llm.stub import StubEmbeddingProvider
from conversation_service.infrastructure.projection_models import (
    MenuProjectionRow,
    embedding_dim,
)
from conversation_service.infrastructure.projection_repository import SqlProjectionRepository
from conversation_service.infrastructure.retrieval_repository import SqlRetrievalRepository
from platform_lib.db import async_database_url

POSTGRES_URL = os.environ.get("CONVERSATION_IT_DATABASE_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="CONVERSATION_IT_DATABASE_URL is not set")

TENANT, OTHER = "it_retrieval_a", "it_retrieval_b"
NOW = datetime(2026, 12, 1, tzinfo=UTC)

MENU = [
    (TENANT, "p1", "همبرگر مرغ", ("همبر مرغ",), True),
    (TENANT, "p2", "پیتزا پپرونی", ("پپرونی",), True),
    (TENANT, "p3", "منوی یک نفره", (), False),  # unavailable but must be found
    (TENANT, "p4", "دوغ", (), True),
    (OTHER, "x1", "همبرگر مرغ", ("همبر مرغ",), True),  # another tenant's twin
]


def _alembic_config(url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["database_url"] = url
    return config


def run_async(test):
    """Run an async test body with `asyncio.run` (the suite has no asyncio plugin)."""

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


@pytest.fixture
def retriever():
    assert POSTGRES_URL
    # the migration test downgrades to 0001 when it runs first
    command.upgrade(_alembic_config(POSTGRES_URL), "head")
    engine = create_async_engine(async_database_url(POSTGRES_URL), poolclass=pool.NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    embedder = StubEmbeddingProvider(embedding_dim())

    async def clean() -> None:
        async with sessions() as session, session.begin():
            await session.execute(
                delete(MenuProjectionRow).where(MenuProjectionRow.tenant_id.in_([TENANT, OTHER]))
            )

    async def seed() -> None:
        await clean()
        async with sessions() as session, session.begin():
            repo = SqlProjectionRepository(session)
            for tenant, pid, name, aliases, available in MENU:
                item = with_item_facts(
                    ProjectedItem(tenant_id=tenant, product_id=pid),
                    ItemFacts(name, aliases, "", "", 1000, ()),
                    NOW,
                )
                item = with_availability(item, available, NOW)
                item = replace(item, embedding_source_hash=source_hash(item.search_text))
                (vector,) = await embedder.embed([item.search_text])
                await repo.save(item, vector)
            # an availability event arrived before any item facts: not retrievable yet
            await repo.save(
                with_availability(ProjectedItem(tenant_id=TENANT, product_id="p9"), True, NOW),
                (await embedder.embed(["همبرگر مرغ"]))[0],
            )

    asyncio.run(seed())
    repository = SqlRetrievalRepository(sessions)
    yield HybridRetriever(repository, repository, embedder)
    asyncio.run(clean())
    asyncio.run(engine.dispose())


@run_async
async def test_finds_item_by_alias_and_keeps_tenants_apart(retriever) -> None:
    result = await retriever.retrieve(TENANT, "دو تا همبر مرغ میخوام")
    assert [c.product_id for c in result][0] == "p1"
    assert "x1" not in [c.product_id for c in result]
    other = await retriever.retrieve(OTHER, "همبر مرغ")
    assert [c.product_id for c in other] == ["x1"]


@run_async
async def test_unavailable_item_is_returned_with_its_flag(retriever) -> None:
    result = await retriever.retrieve(TENANT, "منوی یک نفره دارید؟")
    top = result[0]
    assert (top.product_id, top.is_available) == ("p3", False)
    assert top.display_price == 1000


@run_async
async def test_number_words_in_names_still_match(retriever) -> None:
    # «یک» must not be rewritten to «1» before the lexical search.
    result = await retriever.retrieve(TENANT, "یک نفره")
    assert result[0].product_id == "p3" and result[0].matched_by in ("lexical", "both")


@run_async
async def test_rows_without_item_facts_are_not_retrievable(retriever) -> None:
    result = await retriever.retrieve(TENANT, "همبرگر مرغ")
    assert "p9" not in [c.product_id for c in result]


@run_async
async def test_unrelated_message_returns_no_candidates(retriever) -> None:
    assert await retriever.retrieve(TENANT, "هوا امروز چطوره؟") == []


@run_async
async def test_vector_score_comes_from_the_embedding(retriever) -> None:
    # The stub embeds the same text to the same vector, so the cosine score is 1.
    top = (await retriever.retrieve(TENANT, "دوغ"))[0]
    assert top.product_id == "p4" and top.vector_score == pytest.approx(1.0, abs=1e-3)

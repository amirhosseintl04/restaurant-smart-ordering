"""Measure hybrid retrieval on the golden set sample menu (task I2-04, SAD 9.1, QA-AI1).

Loads the sample menu of `docs/ai/golden-set-v0.md` into `menu_projection` for a throwaway
tenant, runs every golden message through the retriever, prints recall@k of the expected
product IDs, the share of messages with no candidates and the latency per call, then deletes
the scratch rows. Two runs are printed: lexical only (embedding provider forced to fail) and
hybrid with the configured provider (stub unless LLM_PROVIDER=openai and its variables are set).

    DATABASE_URL=postgresql+asyncpg://... uv run python scripts/retrieval_eval.py

The golden set is a draft: its labels are a test corpus, not truth.
"""

import asyncio
import os
import re
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from conversation_service.api.settings import ConversationSettings
from conversation_service.application.llm_ports import LLMError
from conversation_service.application.retrieval import (
    DEFAULT_LEXICAL_FLOOR,
    DEFAULT_VECTOR_FLOOR,
    HybridRetriever,
)
from conversation_service.domain.menu_projection import (
    ItemFacts,
    ProjectedItem,
    source_hash,
    with_availability,
    with_item_facts,
)
from conversation_service.infrastructure.llm.factory import build_embedding_provider
from conversation_service.infrastructure.projection_models import MenuProjectionRow
from conversation_service.infrastructure.projection_repository import SqlProjectionRepository
from conversation_service.infrastructure.retrieval_repository import SqlRetrievalRepository
from platform_lib.db import async_database_url

GOLDEN_SET = Path(__file__).resolve().parents[3] / "docs" / "ai" / "golden-set-v0.md"
TENANT = "eval_tenant"
KS = (3, 5, 8)
ID = re.compile(r"p_\d+")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_golden_set(path: Path = GOLDEN_SET) -> tuple[list[dict], list[dict]]:
    menu: list[dict] = []
    messages: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = _cells(line) if line.startswith("|") else []
        if len(cells) == 5 and ID.fullmatch(cells[0]):
            aliases = [a.strip() for a in re.split(r"[،,]", cells[4]) if a.strip() not in ("", "—")]
            menu.append(
                {"id": cells[0], "name": cells[1], "price": int(cells[3]), "aliases": aliases}
            )
        elif len(cells) == 5 and cells[0].isdigit():
            messages.append(
                {"n": int(cells[0]), "text": cells[1], "expected": ID.findall(cells[3])}
            )
    return menu, messages


class FailingEmbedder:
    dimension = 1

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise LLMError("embedding disabled for the lexical-only run")


async def seed(sessions: async_sessionmaker, embedder, menu: list[dict]) -> None:
    now = datetime.now(UTC)
    texts: list[ProjectedItem] = []
    for entry in menu:
        item = ProjectedItem(tenant_id=TENANT, product_id=entry["id"])
        facts = ItemFacts(entry["name"], tuple(entry["aliases"]), "", "", entry["price"], ())
        texts.append(with_availability(with_item_facts(item, facts, now), True, now))
    vectors = await embedder.embed([i.search_text for i in texts])
    async with sessions() as session, session.begin():
        repo = SqlProjectionRepository(session)
        for item, vector in zip(texts, vectors, strict=True):
            stored = replace(item, embedding_source_hash=source_hash(item.search_text))
            await repo.save(stored, vector)


async def run(label: str, retriever: HybridRetriever, messages: list[dict]) -> None:
    hits = {k: 0 for k in KS}
    expected_total = 0
    empty = 0
    latencies: list[float] = []
    out_of_scope_empty = out_of_scope = 0
    for message in messages:
        started = time.perf_counter()
        found = await retriever.retrieve(TENANT, message["text"], top_k=max(KS))
        latencies.append((time.perf_counter() - started) * 1000)
        ids = [c.product_id for c in found]
        if not found:
            empty += 1
        if not message["expected"]:
            out_of_scope += 1
            out_of_scope_empty += not found
        for expected in message["expected"]:
            expected_total += 1
            for k in KS:
                hits[k] += expected in ids[:k]
    recalls = "  ".join(f"recall@{k}={hits[k] / expected_total:.3f}" for k in KS)
    print(f"[{label}] {recalls}  (expected ids: {expected_total}, messages: {len(messages)})")
    print(
        f"[{label}] zero candidates: {empty}/{len(messages)} = {empty / len(messages):.0%}; "
        f"of {out_of_scope} messages without expected items: {out_of_scope_empty} empty"
    )
    print(
        f"[{label}] latency ms: mean={statistics.mean(latencies):.1f} "
        f"p95={sorted(latencies)[int(len(latencies) * 0.95) - 1]:.1f} max={max(latencies):.1f}"
    )


async def main() -> None:
    url = os.environ.get("DATABASE_URL") or os.environ.get("CONVERSATION_IT_DATABASE_URL")
    if not url:
        sys.exit("Set DATABASE_URL to a migrated conversation_db (vector and pg_trgm enabled).")
    settings = ConversationSettings(
        service_name="conversation-service", database_url=url, order_base_url="http://unused"
    )
    embedder = build_embedding_provider(settings)
    menu, messages = parse_golden_set()
    engine = create_async_engine(async_database_url(url))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repository = SqlRetrievalRepository(sessions)
    print(
        f"provider={settings.llm_provider} menu={len(menu)} messages={len(messages)} "
        f"floors: lexical={DEFAULT_LEXICAL_FLOOR} vector={DEFAULT_VECTOR_FLOOR}"
    )
    try:
        await seed(sessions, embedder, menu)
        await run(
            "lexical only", HybridRetriever(repository, repository, FailingEmbedder()), messages
        )
        await run("hybrid", HybridRetriever(repository, repository, embedder), messages)
    finally:
        async with sessions() as session, session.begin():
            await session.execute(
                delete(MenuProjectionRow).where(MenuProjectionRow.tenant_id == TENANT)
            )
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())

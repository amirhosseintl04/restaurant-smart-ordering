"""Menu projection use cases: event handlers and snapshot rebuild (SAD 8.3, 6.3; ADR-08, ADR-17).

Handlers run inside the platform's `process_once`; they never commit, ack or publish. An
embedding failure (`LLMError`) propagates so the platform retry path handles the event (F1-17).
The embedding is recomputed only when the embedded text (`search_text`) changed, compared by
`embedding_source_hash`. The LLM never decides price, availability or promotions: these facts
come from Catalog events and snapshots only (SAD 9, ADR-07).
"""

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Protocol

from conversation_service.application.llm_ports import EmbeddingProvider
from conversation_service.domain.menu_projection import (
    ActivePromotion,
    Complement,
    ItemFacts,
    ProjectedItem,
    needs_embedding,
    source_hash,
    with_availability,
    with_item_facts,
    with_promotion,
    with_promotion_expired,
)
from platform_lib.envelope import EventEnvelope
from platform_lib.logs import get_logger

logger = get_logger(__name__)

HANDLED_EVENT_TYPES = (
    "MenuItemUpdated",
    "MenuItemAvailabilityChanged",
    "PromotionActivated",
    "PromotionExpired",
)
EMBED_BATCH_SIZE = 32


class ProjectionRepository(Protocol):
    """Persistence of the projection; every method is scoped to one tenant (SAD 8.2)."""

    async def get(self, tenant_id: str, product_id: str) -> ProjectedItem | None: ...

    async def get_items(
        self, tenant_id: str, product_ids: Sequence[str]
    ) -> dict[str, ProjectedItem]: ...

    async def save(self, item: ProjectedItem, embedding: list[float] | None = None) -> None:
        """Insert or update; `embedding=None` keeps the stored vector."""
        ...

    async def list_stale_ids(self, tenant_id: str, not_after: datetime) -> list[str]:
        """Product IDs whose newest fact is not newer than `not_after` (rebuild removal)."""
        ...

    async def delete(self, tenant_id: str, product_ids: Sequence[str]) -> int: ...


ProjectionUnitOfWork = Callable[[], AbstractAsyncContextManager[ProjectionRepository]]


@dataclass(frozen=True, slots=True)
class SnapshotItem:
    product_id: str
    facts: ItemFacts
    is_available: bool
    promotion: ActivePromotion | None


@dataclass(frozen=True, slots=True)
class SnapshotPage:
    generated_at: datetime
    items: tuple[SnapshotItem, ...]


class SnapshotSource(Protocol):
    def pages(self, tenant_id: str) -> AsyncIterator[SnapshotPage]:
        """Every page of Catalog's tenant snapshot (an empty menu is one empty page); raises
        when Catalog is unavailable."""
        ...


def _parse_facts(data: dict[str, Any]) -> ItemFacts:
    return ItemFacts(
        name=data["name"],
        aliases=tuple(data["aliases"]),
        description=data["description"],
        category=data["category"],
        price=int(data["price"]),
        complements=tuple(
            Complement(c["product_id"], int(c["priority"])) for c in data["complements"]
        ),
    )


async def _embed_if_needed(
    item: ProjectedItem, embedder: EmbeddingProvider
) -> tuple[ProjectedItem, list[float] | None]:
    if not needs_embedding(item):
        return item, None
    (vector,) = await embedder.embed([item.search_text])
    return replace(item, embedding_source_hash=source_hash(item.search_text)), vector


async def apply_event(
    repo: ProjectionRepository, embedder: EmbeddingProvider, envelope: EventEnvelope
) -> bool:
    """Apply one Catalog event to the projection; False when it was stale or unhandled."""
    data = envelope.data
    tenant_id, at = envelope.tenant_id, envelope.occurred_at
    product_id = data["product_id"]
    current = await repo.get(tenant_id, product_id) or ProjectedItem(tenant_id, product_id)

    match envelope.event_type:
        case "MenuItemUpdated":
            updated = with_item_facts(current, _parse_facts(data), at)
        case "MenuItemAvailabilityChanged":
            updated = with_availability(current, bool(data["is_available"]), at)
        case "PromotionActivated":
            promotion = ActivePromotion(
                data["promotion_id"],
                int(data["discount"]),
                parse_utc(data["valid_until"]),
            )
            updated = with_promotion(current, promotion, at)
        case "PromotionExpired":
            updated = with_promotion_expired(current, data["promotion_id"], at)
        case _:
            return False

    if updated is current:
        logger.info("projection_event_stale", event_type=envelope.event_type, product_id=product_id)
        return False
    updated, embedding = await _embed_if_needed(updated, embedder)
    await repo.save(updated, embedding)
    logger.info(
        "projection_updated",
        event_type=envelope.event_type,
        product_id=product_id,
        embedded=embedding is not None,
    )
    return True


def parse_utc(value: str) -> datetime:
    """ISO-8601 UTC string (with `Z`) to an aware datetime."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _from_snapshot(
    current: ProjectedItem | None, tenant_id: str, entry: SnapshotItem, at: datetime
) -> ProjectedItem:
    item = current or ProjectedItem(tenant_id, entry.product_id)
    item = with_item_facts(item, entry.facts, at)
    item = with_availability(item, entry.is_available, at)
    return with_promotion(item, entry.promotion, at)


@dataclass(frozen=True, slots=True)
class RebuildResult:
    tenant_id: str
    upserted: int
    embedded: int
    removed: int


async def rebuild_projection(
    tenant_id: str,
    source: SnapshotSource,
    unit_of_work: ProjectionUnitOfWork,
    embedder: EmbeddingProvider,
) -> RebuildResult:
    """Make the tenant's projection match Catalog's snapshot (SAD 8.3, ADR-08).

    Snapshot facts carry `generated_at` as their `occurred_at`, so events newer than the
    snapshot are kept (ADR-17). Items missing from the snapshot are removed only when their
    newest fact is not newer than the snapshot. Safe to repeat.
    """
    seen: set[str] = set()
    upserted = embedded = 0
    oldest: datetime | None = None
    async for page in source.pages(tenant_id):
        oldest = page.generated_at if oldest is None else min(oldest, page.generated_at)
        for start in range(0, len(page.items), EMBED_BATCH_SIZE):
            batch = page.items[start : start + EMBED_BATCH_SIZE]
            async with unit_of_work() as repo:
                existing = await repo.get_items(tenant_id, [e.product_id for e in batch])
                items = [
                    _from_snapshot(existing.get(e.product_id), tenant_id, e, page.generated_at)
                    for e in batch
                ]
                stale = [i for i in items if needs_embedding(i)]
                vectors = await embedder.embed([i.search_text for i in stale]) if stale else []
                by_id = {i.product_id: v for i, v in zip(stale, vectors, strict=True)}
                for item in items:
                    vector = by_id.get(item.product_id)
                    if vector is not None:
                        item = replace(item, embedding_source_hash=source_hash(item.search_text))
                    await repo.save(item, vector)
                upserted += len(items)
                embedded += len(stale)
            seen.update(e.product_id for e in batch)

    removed = 0
    if oldest is not None:
        async with unit_of_work() as repo:
            gone = [p for p in await repo.list_stale_ids(tenant_id, oldest) if p not in seen]
            removed = await repo.delete(tenant_id, gone) if gone else 0
    logger.info(
        "projection_rebuilt",
        tenant_id=tenant_id,
        upserted=upserted,
        embedded=embedded,
        removed=removed,
    )
    return RebuildResult(tenant_id, upserted, embedded, removed)

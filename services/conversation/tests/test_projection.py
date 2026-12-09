"""Catalog event handlers, snapshot rebuild and the repository on SQLite (SAD 8.3, 6.3).

Handlers run through the real `process_once` and the migrated schema. Catalog is an
`httpx.MockTransport`; embeddings come from a counting wrapper around the deterministic stub.
"""

import asyncio
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from conversation_service.application.llm_ports import LLMError
from conversation_service.application.projection import rebuild_projection
from conversation_service.infrastructure.catalog_client import (
    CatalogUnavailableError,
    HttpCatalogSnapshot,
    build_catalog_client,
)
from conversation_service.infrastructure.llm.stub import StubEmbeddingProvider
from conversation_service.infrastructure.models import ProcessedEvent
from conversation_service.infrastructure.projection_consumer import (
    RebuildOnStart,
    projection_event_handlers,
)
from conversation_service.infrastructure.projection_models import MenuProjectionRow
from conversation_service.infrastructure.projection_repository import (
    SqlProjectionRepository,
    sql_unit_of_work,
)
from platform_lib.envelope import parse_envelope
from platform_lib.outbox import process_once

TENANT = "rest_42"
OTHER = "rest_99"
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


class CountingEmbedder:
    def __init__(self, dimension: int = 16) -> None:
        self._stub = StubEmbeddingProvider(dimension)
        self.texts: list[str] = []
        self.fail = False

    @property
    def dimension(self) -> int:
        return self._stub.dimension

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self.fail:
            raise LLMError("embedding provider is down")
        self.texts.extend(texts)
        return await self._stub.embed(texts)


def iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def event(event_type: str, data: dict, *, at: datetime = T0, tenant: str = TENANT) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "event_version": 1,
        "occurred_at": iso(at),
        "producer": "catalog-service",
        "tenant_id": tenant,
        "correlation_id": "corr-1",
        "data": data,
    }


def item_data(product_id: str = "p_12", name: str = "همبرگر مرغ", price: int = 185000) -> dict:
    return {
        "product_id": product_id,
        "name": name,
        "aliases": ["همبر مرغ"],
        "description": "فیله مرغ",
        "price": price,
        "category": "برگر",
        "complements": [{"product_id": "p_44", "priority": 1}],
    }


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def embedder() -> CountingEmbedder:
    return CountingEmbedder()


def deliver(sessions: async_sessionmaker, embedder: CountingEmbedder, raw: dict) -> bool:
    envelope = parse_envelope(raw)
    handler = projection_event_handlers(embedder)[envelope.event_type]
    return asyncio.run(process_once(sessions, ProcessedEvent, envelope, handler))


def row(sessions: async_sessionmaker, product_id: str = "p_12", tenant: str = TENANT):
    async def read():
        async with sessions() as session:
            return await SqlProjectionRepository(session).get(tenant, product_id)

    return asyncio.run(read())


def raw_row(sessions: async_sessionmaker, product_id: str = "p_12") -> MenuProjectionRow:
    async def read():
        async with sessions() as session:
            return await session.get(MenuProjectionRow, (TENANT, product_id))

    return asyncio.run(read())


def test_handler_map_covers_the_catalog_events(embedder: CountingEmbedder) -> None:
    assert set(projection_event_handlers(embedder)) == {
        "MenuItemUpdated",
        "MenuItemAvailabilityChanged",
        "PromotionActivated",
        "PromotionExpired",
    }


def test_item_updated_creates_row_with_embedding_and_unknown_availability(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    assert deliver(sessions, embedder, event("MenuItemUpdated", item_data())) is True

    item = row(sessions)
    assert item.name == "همبرگر مرغ"
    assert item.display_price == 185000
    assert item.is_available is False  # ADR-16: unknown counts as unavailable
    assert item.availability_at is None
    assert item.complements[0].product_id == "p_44"
    assert raw_row(sessions).embedding is not None
    assert len(raw_row(sessions).embedding) == 16
    assert embedder.texts == [item.search_text]


def test_availability_event_sets_the_flag(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    deliver(sessions, embedder, event("MenuItemUpdated", item_data()))
    raw = event("MenuItemAvailabilityChanged", {"product_id": "p_12", "is_available": True})
    deliver(sessions, embedder, raw | {"occurred_at": iso(T0 + timedelta(seconds=5))})

    assert row(sessions).is_available is True
    assert len(embedder.texts) == 1  # availability does not touch the embedding


def test_availability_before_item_creates_row_outside_retrieval(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    deliver(
        sessions,
        embedder,
        event("MenuItemAvailabilityChanged", {"product_id": "p_9", "is_available": True}),
    )

    item = row(sessions, "p_9")
    assert item.is_available is True
    assert item.name == "" and item.item_at is None
    assert raw_row(sessions, "p_9").embedding is None
    assert embedder.texts == []

    async def retrievable() -> list[str]:
        async with sessions() as session:
            query = SqlProjectionRepository(session).select_items(TENANT)
            return [r.product_id for r in await session.scalars(query)]

    assert asyncio.run(retrievable()) == []

    # the item update that arrives later fills the row and the availability stays
    deliver(
        sessions, embedder, event("MenuItemUpdated", item_data("p_9"), at=T0 + timedelta(seconds=1))
    )
    assert row(sessions, "p_9").is_available is True
    assert asyncio.run(retrievable()) == ["p_9"]


def test_out_of_order_events_never_overwrite_newer_facts(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    newer, older = T0 + timedelta(minutes=5), T0
    deliver(sessions, embedder, event("MenuItemUpdated", item_data(name="نام جدید"), at=newer))
    deliver(sessions, embedder, event("MenuItemUpdated", item_data(name="نام قدیمی"), at=older))
    deliver(
        sessions,
        embedder,
        event(
            "MenuItemAvailabilityChanged", {"product_id": "p_12", "is_available": False}, at=newer
        ),
    )
    deliver(
        sessions,
        embedder,
        event(
            "MenuItemAvailabilityChanged", {"product_id": "p_12", "is_available": True}, at=older
        ),
    )

    item = row(sessions)
    assert item.name == "نام جدید"
    assert item.is_available is False
    assert len(embedder.texts) == 1  # the stale update embedded nothing


def test_embedding_recomputed_only_when_text_changes(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    deliver(sessions, embedder, event("MenuItemUpdated", item_data()))
    deliver(
        sessions,
        embedder,
        event("MenuItemUpdated", item_data(price=190000), at=T0 + timedelta(seconds=1)),
    )
    assert len(embedder.texts) == 1
    assert row(sessions).display_price == 190000

    deliver(
        sessions,
        embedder,
        event("MenuItemUpdated", item_data(name="چیکن برگر"), at=T0 + timedelta(seconds=2)),
    )
    assert len(embedder.texts) == 2


def test_embedding_failure_propagates_and_rolls_back(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    embedder.fail = True
    raw = event("MenuItemUpdated", item_data())

    with pytest.raises(LLMError):
        deliver(sessions, embedder, raw)

    assert row(sessions) is None

    async def processed() -> int:
        async with sessions() as session:
            return await session.scalar(select(func.count()).select_from(ProcessedEvent))

    assert asyncio.run(processed()) == 0  # the retry path can deliver it again
    embedder.fail = False
    assert deliver(sessions, embedder, raw) is True
    assert row(sessions).name == "همبرگر مرغ"


def test_duplicate_delivery_has_no_second_effect(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    raw = event("MenuItemUpdated", item_data())
    assert deliver(sessions, embedder, raw) is True
    assert deliver(sessions, embedder, raw) is False
    assert len(embedder.texts) == 1


def test_promotion_activation_and_matching_expiry(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    promo = {
        "promotion_id": "promo_7",
        "product_id": "p_12",
        "discount": 20,
        "valid_until": iso(T0 + timedelta(hours=5)),
    }
    deliver(sessions, embedder, event("PromotionActivated", promo))
    active = row(sessions).active_promotion
    assert (active.promotion_id, active.discount) == ("promo_7", 20)
    assert active.valid_until == T0 + timedelta(hours=5)

    other = {"promotion_id": "promo_other", "product_id": "p_12"}
    deliver(sessions, embedder, event("PromotionExpired", other, at=T0 + timedelta(minutes=1)))
    assert row(sessions).active_promotion is not None

    expired = {"promotion_id": "promo_7", "product_id": "p_12"}
    deliver(sessions, embedder, event("PromotionExpired", expired, at=T0 + timedelta(minutes=2)))
    assert row(sessions).active_promotion is None


def test_expiry_arriving_before_its_activation_wins(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    expired = {"promotion_id": "promo_7", "product_id": "p_12"}
    deliver(sessions, embedder, event("PromotionExpired", expired, at=T0 + timedelta(minutes=2)))
    promo = {**expired, "discount": 20, "valid_until": iso(T0 + timedelta(hours=5))}
    deliver(sessions, embedder, event("PromotionActivated", promo, at=T0))
    assert row(sessions).active_promotion is None


def test_tenants_are_isolated(sessions: async_sessionmaker, embedder: CountingEmbedder) -> None:
    deliver(sessions, embedder, event("MenuItemUpdated", item_data()))
    deliver(sessions, embedder, event("MenuItemUpdated", item_data(name="کباب"), tenant=OTHER))

    assert row(sessions).name == "همبرگر مرغ"
    assert row(sessions, tenant=OTHER).name == "کباب"

    async def lookups() -> tuple[dict, dict, int]:
        async with sessions() as session:
            repo = SqlProjectionRepository(session)
            return (
                await repo.get_items(TENANT, ["p_12"]),
                await repo.get_items("rest_unknown", ["p_12"]),
                await repo.count(OTHER),
            )

    mine, nobody, other_count = asyncio.run(lookups())
    assert mine["p_12"].name == "همبرگر مرغ"
    assert nobody == {}
    assert other_count == 1


# --- snapshot rebuild -------------------------------------------------------------------


def snapshot_item(product_id: str, name: str, *, available: bool = True, promo=None) -> dict:
    return {
        "product_id": product_id,
        "name": name,
        "aliases": [],
        "description": "",
        "category": "برگر",
        "price": 1000,
        "is_available": available,
        "active_promotion": promo,
        "complements": [],
    }


class FakeCatalog:
    """Two pages for TENANT; records headers and cursors."""

    def __init__(self, generated_at: datetime = T0 + timedelta(hours=1)) -> None:
        self.generated_at = generated_at
        self.requests: list[httpx.Request] = []
        self.pages = {
            None: (
                [snapshot_item("p_1", "همبرگر"), snapshot_item("p_2", "نوشابه", available=False)],
                "c2",
            ),
            "c2": (
                [
                    snapshot_item(
                        "p_3",
                        "سیب‌زمینی",
                        promo={
                            "promotion_id": "promo_1",
                            "discount": 10,
                            "valid_until": iso(T0 + timedelta(days=1)),
                        },
                    )
                ],
                None,
            ),
        }
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"title": "boom"})
        items, next_cursor = self.pages[request.url.params.get("cursor")]
        return httpx.Response(
            200,
            json={
                "generated_at": iso(self.generated_at),
                "items": items,
                "next_cursor": next_cursor,
            },
        )


def run_rebuild(sessions, embedder, catalog: FakeCatalog, tenant: str = TENANT):
    client = build_catalog_client("http://catalog-svc:8000", httpx.MockTransport(catalog))

    async def go():
        try:
            return await rebuild_projection(
                tenant, HttpCatalogSnapshot(client), sql_unit_of_work(sessions), embedder
            )
        finally:
            await client.aclose()

    return asyncio.run(go())


def test_rebuild_pages_and_fills_the_projection(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    catalog = FakeCatalog()
    result = run_rebuild(sessions, embedder, catalog)

    assert (result.upserted, result.embedded, result.removed) == (3, 3, 0)
    assert [r.url.params.get("cursor") for r in catalog.requests] == [None, "c2"]
    assert all(r.headers["X-Tenant-Id"] == TENANT for r in catalog.requests)
    assert all(r.headers["X-Correlation-Id"] for r in catalog.requests)
    assert row(sessions, "p_1").is_available is True
    assert row(sessions, "p_2").is_available is False
    assert row(sessions, "p_3").active_promotion.promotion_id == "promo_1"
    assert raw_row(sessions, "p_3").embedding is not None


def test_rebuild_converges_and_does_not_reembed_unchanged_items(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    run_rebuild(sessions, embedder, FakeCatalog())
    second = run_rebuild(sessions, embedder, FakeCatalog(T0 + timedelta(hours=2)))

    assert (second.upserted, second.embedded, second.removed) == (3, 0, 0)
    assert len(embedder.texts) == 3


def test_rebuild_removes_items_missing_from_the_snapshot(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    deliver(sessions, embedder, event("MenuItemUpdated", item_data("p_gone"), at=T0))
    result = run_rebuild(sessions, embedder, FakeCatalog())

    assert result.removed == 1
    assert row(sessions, "p_gone") is None
    assert row(sessions, "p_1") is not None


def test_rebuild_keeps_items_changed_after_the_snapshot_and_newer_facts(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    catalog = FakeCatalog()  # generated_at = T0 + 1h
    later = catalog.generated_at + timedelta(minutes=1)
    deliver(sessions, embedder, event("MenuItemUpdated", item_data("p_new"), at=later))
    deliver(
        sessions,
        embedder,
        event(
            "MenuItemAvailabilityChanged", {"product_id": "p_1", "is_available": False}, at=later
        ),
    )
    run_rebuild(sessions, embedder, catalog)

    assert row(sessions, "p_new") is not None  # created after the snapshot: not removed
    assert row(sessions, "p_1").is_available is False  # the newer event wins over the snapshot


def test_rebuild_with_empty_menu_removes_everything_older(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    deliver(sessions, embedder, event("MenuItemUpdated", item_data()))
    catalog = FakeCatalog()
    catalog.pages = {None: ([], None)}
    assert run_rebuild(sessions, embedder, catalog).removed == 1


def test_rebuild_only_touches_its_tenant(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    deliver(sessions, embedder, event("MenuItemUpdated", item_data("p_x"), tenant=OTHER))
    run_rebuild(sessions, embedder, FakeCatalog())
    assert row(sessions, "p_x", tenant=OTHER) is not None


def test_catalog_failure_raises(sessions: async_sessionmaker, embedder: CountingEmbedder) -> None:
    catalog = FakeCatalog()
    catalog.status = 503
    with pytest.raises(CatalogUnavailableError):
        run_rebuild(sessions, embedder, catalog)


def test_rebuild_embedding_failure_raises(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    embedder.fail = True
    with pytest.raises(LLMError):
        run_rebuild(sessions, embedder, FakeCatalog())


def test_rebuild_on_start_retries_with_backoff(
    sessions: async_sessionmaker, embedder: CountingEmbedder
) -> None:
    catalog = FakeCatalog()
    catalog.status = 503
    client = build_catalog_client("http://catalog-svc:8000", httpx.MockTransport(catalog))

    async def go() -> None:
        runner = RebuildOnStart(
            [TENANT],
            HttpCatalogSnapshot(client),
            sql_unit_of_work(sessions),
            embedder,
            initial_backoff_s=0.01,
            max_backoff_s=0.02,
        )
        runner.start()
        while len(catalog.requests) < 2:
            await asyncio.sleep(0.01)
        catalog.status = 200
        await asyncio.wait_for(runner.wait(), 5)
        await runner.stop()
        await client.aclose()

    asyncio.run(go())
    assert row(sessions, "p_1") is not None

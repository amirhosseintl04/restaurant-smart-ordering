"""Commands that publish events (I2-03a): outbox rows, schemas, expiry, publish_menu, tenants."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from catalog_service import config
from catalog_service.application.commands import (
    ItemDraft,
    ItemNotFoundError,
    PromotionNotFoundError,
    activate_promotion,
    expire_promotion,
    set_item_availability,
    upsert_menu_item,
)
from catalog_service.domain.menu import Complement
from catalog_service.infrastructure.expiry import expire_once
from catalog_service.infrastructure.models import Outbox, PromotionRow
from catalog_service.infrastructure.repository import SqlMenuReader
from catalog_service.infrastructure.writer import SqlMenuWriter, outbox_publisher
from catalog_service.publish_menu import publish_menus
from platform_lib.db import session_factory

TENANT = "rest_42"
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"


def _validator(event_type: str) -> Draft202012Validator:
    registry = Registry().with_resources(
        (p.name, Resource.from_contents(json.loads(p.read_text("utf-8"))))
        for p in EVENTS_DIR.glob("*.schema.json")
    )
    schema = json.loads((EVENTS_DIR / f"{event_type}.schema.json").read_text("utf-8"))
    return Draft202012Validator(schema, registry=registry, format_checker=None)


def run(engine: AsyncEngine, work):
    """Run `work(session, writer, publish)` in one transaction; returns its result."""

    async def main():
        async with session_factory(engine)() as session, session.begin():
            return await work(session, SqlMenuWriter(session), outbox_publisher(session))

    return asyncio.run(main())


def outbox(engine: AsyncEngine, tenant: str | None = None) -> list[Outbox]:
    async def main():
        async with session_factory(engine)() as session:
            query = select(Outbox).order_by(Outbox.created_at, Outbox.event_type)
            if tenant:
                query = query.where(Outbox.tenant_id == tenant)
            return list((await session.scalars(query)).all())

    return asyncio.run(main())


def assert_valid(rows: list[Outbox]) -> None:
    for row in rows:
        _validator(row.event_type).validate(row.payload)
        assert row.routing_key.startswith("catalog.")
        assert row.payload["producer"] == "catalog-service"
        assert row.payload["tenant_id"] == row.tenant_id


def draft(**overrides) -> ItemDraft:
    values = dict(
        product_id="p_50",
        name="دوغ",
        category_id="c_drink",
        category_name="نوشیدنی",
        price=30000,
        description="",
        aliases=("دوغ محلی",),
        complements=(Complement("p_12", 1),),
    )
    values.update(overrides)
    return ItemDraft(**values)


def test_upsert_new_item_publishes_update_and_availability(engine: AsyncEngine) -> None:
    run(
        engine,
        lambda s, w, p: upsert_menu_item(w, p, TENANT, draft(), correlation_id="c-1"),
    )
    rows = outbox(engine)
    assert sorted(r.event_type for r in rows) == [
        "MenuItemAvailabilityChanged",
        "MenuItemUpdated",
    ]
    assert_valid(rows)
    assert {r.correlation_id for r in rows} == {"c-1"}
    updated = next(r for r in rows if r.event_type == "MenuItemUpdated").payload["data"]
    assert updated["complements"] == [{"product_id": "p_12", "priority": 1}]
    assert updated["aliases"] == ["دوغ محلی"]
    assert updated["category"] == "نوشیدنی"
    assert "is_available" not in updated  # ADR-16 E13
    available = next(r for r in rows if r.event_type == "MenuItemAvailabilityChanged")
    assert available.payload["data"] == {"product_id": "p_50", "is_available": True}


def test_upsert_existing_item_without_availability_change_publishes_only_update(
    engine: AsyncEngine,
) -> None:
    run(engine, lambda s, w, p: upsert_menu_item(w, p, TENANT, draft(), correlation_id="c-1"))
    before = len(outbox(engine))
    run(engine, lambda s, w, p: upsert_menu_item(w, p, TENANT, draft(price=35000)))
    rows = outbox(engine)
    assert len(rows) == before + 1
    assert [r.event_type for r in rows].count("MenuItemAvailabilityChanged") == 1
    assert 35000 in [r.payload["data"].get("price") for r in rows]
    # Changing availability through an upsert publishes the availability event too.
    run(engine, lambda s, w, p: upsert_menu_item(w, p, TENANT, draft(is_available=False)))
    types = [r.event_type for r in outbox(engine)]
    assert types.count("MenuItemAvailabilityChanged") == 2  # creation + the change


def test_set_availability_publishes_on_change_only(engine: AsyncEngine) -> None:
    assert run(engine, lambda s, w, p: set_item_availability(w, p, TENANT, "p_31", False))
    assert not run(engine, lambda s, w, p: set_item_availability(w, p, TENANT, "p_31", False))
    rows = outbox(engine)
    assert [r.event_type for r in rows] == ["MenuItemAvailabilityChanged"]
    assert rows[0].payload["data"] == {"product_id": "p_31", "is_available": False}
    assert_valid(rows)
    with pytest.raises(ItemNotFoundError):
        run(engine, lambda s, w, p: set_item_availability(w, p, TENANT, "p_nope", True))


def test_activate_and_expire_promotion(engine: AsyncEngine) -> None:
    until = NOW + timedelta(days=2)
    run(
        engine,
        lambda s, w, p: activate_promotion(
            w,
            p,
            TENANT,
            promotion_id="promo_9",
            product_id="p_31",
            discount=15,
            valid_until=until,
            now=NOW,
            correlation_id="c-2",
        ),
    )
    assert run(engine, lambda s, w, p: expire_promotion(w, p, TENANT, "promo_9", now=NOW))
    assert not run(engine, lambda s, w, p: expire_promotion(w, p, TENANT, "promo_9", now=NOW))
    rows = outbox(engine)
    assert sorted(r.event_type for r in rows) == ["PromotionActivated", "PromotionExpired"]
    assert_valid(rows)
    activated = next(r for r in rows if r.event_type == "PromotionActivated")
    assert activated.payload["data"] == {
        "promotion_id": "promo_9",
        "product_id": "p_31",
        "discount": 15,
        "valid_until": "2026-12-11T10:00:00Z",
    }
    with pytest.raises(PromotionNotFoundError):
        run(engine, lambda s, w, p: expire_promotion(w, p, TENANT, "nope", now=NOW))


def test_activate_rejects_bad_input(engine: AsyncEngine) -> None:
    def call(**kw):
        values = dict(
            promotion_id="x",
            product_id="p_31",
            discount=10,
            valid_until=NOW + timedelta(days=1),
            now=NOW,
        )
        values.update(kw)
        return run(engine, lambda s, w, p: activate_promotion(w, p, TENANT, **values))

    with pytest.raises(ValueError):
        call(discount=0)
    with pytest.raises(ValueError):
        call(valid_until=NOW - timedelta(seconds=1))
    with pytest.raises(ItemNotFoundError):
        call(product_id="p_nope")
    assert outbox(engine) == []


def test_expiry_publishes_once_and_pricing_ignores_expired(engine: AsyncEngine) -> None:
    sessions = session_factory(engine)
    # promo_7 runs until 2030: nothing is due now.
    assert asyncio.run(expire_once(sessions, NOW)) == 0
    after_window = datetime(2031, 1, 1, tzinfo=UTC)
    assert asyncio.run(expire_once(sessions, after_window)) == 4
    assert asyncio.run(expire_once(sessions, after_window)) == 0  # once
    rows = outbox(engine)
    assert [r.event_type for r in rows] == ["PromotionExpired"] * 4
    promo_7 = next(r for r in rows if r.payload["data"]["promotion_id"] == "promo_7")
    assert promo_7.payload["data"] == {"promotion_id": "promo_7", "product_id": "p_44"}
    assert_valid(rows)

    async def promotions():
        async with sessions() as session:
            items = await SqlMenuReader(session).items_by_ids(TENANT, ["p_44"])
            return items[0].promotions

    assert asyncio.run(promotions()) == ()


def test_expired_early_promotion_does_not_price(engine: AsyncEngine) -> None:
    run(engine, lambda s, w, p: expire_promotion(w, p, TENANT, "promo_7", now=NOW))

    async def row():
        async with session_factory(engine)() as session:
            return await session.get(PromotionRow, (TENANT, "promo_7"))

    assert asyncio.run(row()).expired_at is not None


def test_publish_menu_stages_seed_events(engine: AsyncEngine) -> None:
    result = asyncio.run(publish_menus(session_factory(engine), [TENANT], NOW))
    assert result == {TENANT: 44}  # 20 items x 2 events + 4 promotions
    rows = outbox(engine)
    assert_valid(rows)
    kinds = sorted(r.event_type for r in rows)
    assert kinds.count("MenuItemUpdated") == 20
    assert kinds.count("MenuItemAvailabilityChanged") == 20
    assert kinds.count("PromotionActivated") == 4
    p12 = next(
        r.payload["data"]
        for r in rows
        if r.event_type == "MenuItemUpdated" and r.payload["data"]["product_id"] == "p_12"
    )
    assert p12["complements"] == [
        {"product_id": "p_44", "priority": 1},
        {"product_id": "p_31", "priority": 2},
    ]
    assert len({r.correlation_id for r in rows}) == 1


def test_publish_menu_skips_expired_and_past_promotions(engine: AsyncEngine) -> None:
    result = asyncio.run(
        publish_menus(session_factory(engine), [TENANT], datetime(2031, 1, 1, tzinfo=UTC))
    )
    assert result == {TENANT: 40}


def test_tenant_isolation(engine: AsyncEngine, other_tenant: str) -> None:
    asyncio.run(publish_menus(session_factory(engine), [TENANT], NOW))
    assert outbox(engine, other_tenant) == []
    asyncio.run(publish_menus(session_factory(engine), None, NOW))
    other = outbox(engine, other_tenant)
    assert {r.payload["data"]["product_id"] for r in other} == {"p_12", "p_99"}
    names = {r.payload["data"]["name"] for r in other if r.event_type == "MenuItemUpdated"}
    assert names == {"پیتزا", "سالاد"}
    # Availability of the other tenant's p_12 is False and does not leak from rest_42.
    flags = {
        r.payload["data"]["product_id"]: r.payload["data"]["is_available"]
        for r in other
        if r.event_type == "MenuItemAvailabilityChanged"
    }
    assert flags == {"p_12": False, "p_99": True}
    # A change for one tenant never touches the other.
    run(engine, lambda s, w, p: set_item_availability(w, p, other_tenant, "p_12", True))
    assert outbox(engine, TENANT)[-1].tenant_id == TENANT
    assert all(r.tenant_id == other_tenant for r in outbox(engine, other_tenant)[-1:])


def test_config_defaults_and_flags() -> None:
    assert config.expiry_interval_s({}) == 60.0
    assert config.expiry_interval_s({"CATALOG_PROMOTION_EXPIRY_INTERVAL": "5"}) == 5.0
    with pytest.raises(ValueError):
        config.expiry_interval_s({"CATALOG_PROMOTION_EXPIRY_INTERVAL": "0"})
    assert config.publish_on_start({}) is False
    assert config.publish_on_start({"CATALOG_PUBLISH_ON_START": "true"}) is True

"""Publish the current menu as events (I2-03a; SAD 8.3, 6.3; ADR-10, ADR-16).

    python -m catalog_service.publish_menu --tenant rest_42     # one tenant
    python -m catalog_service.publish_menu --all                # every tenant with a menu

For each item it stages `MenuItemUpdated` and `MenuItemAvailabilityChanged`, and for each
promotion that is active now a `PromotionActivated`, all in the outbox of one transaction; the
relay of the running service sends them. A Conversation projection that was filled from the
snapshot can therefore also be (re)built from events. Publishing is idempotent for consumers
(upserts), so running it twice is harmless.

Environment: `DATABASE_URL`, `SERVICE_NAME` (as the service). Set `CATALOG_PUBLISH_ON_START=true`
to run it for all tenants at every service start (default false, used by the demo stack).
"""

import argparse
import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from catalog_service.application.commands import (
    menu_item_availability_changed,
    menu_item_updated,
    promotion_activated,
)
from catalog_service.infrastructure.models import MenuItemRow
from catalog_service.infrastructure.repository import SqlMenuReader
from catalog_service.infrastructure.writer import outbox_publisher
from platform_lib.context import bound_context, new_correlation_id
from platform_lib.db import create_engine, session_factory
from platform_lib.logs import configure_logging, get_logger
from platform_lib.settings import get_settings

PAGE = 200

logger = get_logger(__name__)


async def publish_tenant_menu(
    session: AsyncSession, tenant_id: str, now: datetime, correlation_id: str | None = None
) -> int:
    """Stage the tenant's menu events in `session`'s transaction; returns the event count."""
    publish = outbox_publisher(session)
    reader = SqlMenuReader(session)
    count = 0
    after: str | None = None
    while True:
        items = await reader.items_page(tenant_id, after, PAGE)
        for item in items:
            publish(menu_item_updated(tenant_id, item, correlation_id))
            publish(
                menu_item_availability_changed(
                    tenant_id, item.product_id, item.is_available, correlation_id
                )
            )
            count += 2
            for promotion in item.promotions:
                if promotion.is_active(now):
                    publish(
                        promotion_activated(
                            tenant_id,
                            promotion.promotion_id,
                            item.product_id,
                            promotion.discount,
                            promotion.valid_until,
                            correlation_id,
                        )
                    )
                    count += 1
        if len(items) < PAGE:
            return count
        after = items[-1].product_id


async def tenants_with_menu(session: AsyncSession) -> list[str]:
    rows = await session.scalars(
        select(MenuItemRow.tenant_id).distinct().order_by(MenuItemRow.tenant_id)
    )
    return list(rows)


async def publish_menus(
    sessions: async_sessionmaker[AsyncSession], tenants: Sequence[str] | None, now: datetime
) -> dict[str, int]:
    """Publish for `tenants` (None means all); one transaction per tenant."""
    published: dict[str, int] = {}
    async with sessions() as session:
        names = list(tenants) if tenants is not None else await tenants_with_menu(session)
    for tenant_id in names:
        correlation_id = new_correlation_id()
        with bound_context(correlation_id=correlation_id, tenant_id=tenant_id):
            async with sessions() as session, session.begin():
                published[tenant_id] = await publish_tenant_menu(
                    session, tenant_id, now, correlation_id
                )
            logger.info("menu_published", events=published[tenant_id])
    return published


async def _main(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings.service_name, settings.log_level)
    engine = create_engine(settings)
    try:
        result = await publish_menus(
            session_factory(engine), None if args.all else [args.tenant], datetime.now(UTC)
        )
    finally:
        await engine.dispose()
    for tenant_id, count in result.items():
        print(f"{tenant_id}: {count} events staged in the outbox")  # noqa: T201
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish the menu of a tenant as events.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--tenant", help="tenant ID, e.g. rest_42")
    target.add_argument("--all", action="store_true", help="all tenants with a menu")
    return asyncio.run(_main(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())

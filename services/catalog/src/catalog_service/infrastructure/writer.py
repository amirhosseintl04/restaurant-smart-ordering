"""SQL implementation of the `MenuWriter` port and the outbox publisher (SAD 8.1, 8.2, ADR-10).

Every query filters by `tenant_id`. The caller owns the transaction.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from catalog_service.application.commands import (
    DuePromotion,
    EventPublisher,
    ItemDraft,
    SavedItem,
    StoredPromotion,
)
from catalog_service.infrastructure.models import (
    Category,
    ComplementRule,
    ItemAlias,
    MenuItemRow,
    Outbox,
    PromotionRow,
)
from catalog_service.infrastructure.repository import SqlMenuReader, _utc
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import add_to_outbox


def outbox_publisher(session: AsyncSession) -> EventPublisher:
    """Stages each event in the session's transaction (transactional outbox)."""

    def publish(envelope: EventEnvelope) -> None:
        add_to_outbox(session, Outbox, envelope)

    return publish


class SqlMenuWriter:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save_item(self, tenant_id: str, draft: ItemDraft) -> SavedItem:
        s = self._session
        category = await s.get(Category, (tenant_id, draft.category_id))
        if category is None:
            s.add(
                Category(
                    tenant_id=tenant_id, category_id=draft.category_id, name=draft.category_name
                )
            )
        elif category.name != draft.category_name:
            category.name = draft.category_name
        await s.flush()

        row = await s.get(MenuItemRow, (tenant_id, draft.product_id))
        created = row is None
        previous = None if row is None else row.is_available
        if row is None:
            row = MenuItemRow(tenant_id=tenant_id, product_id=draft.product_id)
            s.add(row)
        row.category_id = draft.category_id
        row.name = draft.name
        row.description = draft.description
        row.price = draft.price
        if draft.is_available is not None:
            row.is_available = draft.is_available
        elif created:
            row.is_available = True
        await s.flush()

        await s.execute(
            delete(ItemAlias).where(
                ItemAlias.tenant_id == tenant_id, ItemAlias.product_id == draft.product_id
            )
        )
        await s.execute(
            delete(ComplementRule).where(
                ComplementRule.tenant_id == tenant_id,
                ComplementRule.product_id == draft.product_id,
            )
        )
        for position, alias in enumerate(dict.fromkeys(draft.aliases)):
            s.add(
                ItemAlias(
                    tenant_id=tenant_id,
                    product_id=draft.product_id,
                    alias=alias,
                    position=position,
                )
            )
        for complement in draft.complements:
            s.add(
                ComplementRule(
                    tenant_id=tenant_id,
                    product_id=draft.product_id,
                    complement_product_id=complement.product_id,
                    priority=complement.priority,
                )
            )
        await s.flush()

        s.expire_all()
        items = await SqlMenuReader(s).items_by_ids(tenant_id, [draft.product_id])
        item = items[0]
        return SavedItem(
            item=item, created=created, availability_changed=previous != item.is_available
        )

    async def set_availability(
        self, tenant_id: str, product_id: str, is_available: bool
    ) -> bool | None:
        row = await self._session.get(MenuItemRow, (tenant_id, product_id))
        if row is None:
            return None
        if row.is_available == is_available:
            return False
        row.is_available = is_available
        await self._session.flush()
        return True

    async def item_exists(self, tenant_id: str, product_id: str) -> bool:
        return await self._session.get(MenuItemRow, (tenant_id, product_id)) is not None

    async def save_promotion(
        self,
        tenant_id: str,
        promotion_id: str,
        product_id: str,
        discount: int,
        valid_from: datetime | None,
        valid_until: datetime,
    ) -> None:
        row = await self._session.get(PromotionRow, (tenant_id, promotion_id))
        if row is None:
            row = PromotionRow(tenant_id=tenant_id, promotion_id=promotion_id)
            self._session.add(row)
        row.product_id = product_id
        row.discount = discount
        row.valid_from = valid_from
        row.valid_until = valid_until
        row.expired_at = None
        await self._session.flush()

    async def get_promotion(self, tenant_id: str, promotion_id: str) -> StoredPromotion | None:
        row = await self._session.get(PromotionRow, (tenant_id, promotion_id))
        if row is None:
            return None
        return StoredPromotion(
            promotion_id=row.promotion_id,
            product_id=row.product_id,
            discount=row.discount,
            valid_until=_utc(row.valid_until),  # type: ignore[arg-type]
            expired=row.expired_at is not None,
        )

    async def mark_expired(self, tenant_id: str, promotion_id: str, at: datetime) -> None:
        row = await self._session.get(PromotionRow, (tenant_id, promotion_id))
        if row is not None:
            row.expired_at = at
            await self._session.flush()

    async def due_promotions(self, now: datetime, limit: int) -> Sequence[DuePromotion]:
        # System job across tenants: each row carries its own tenant_id into the event.
        # SKIP LOCKED keeps two instances from expiring the same promotion (PostgreSQL only).
        rows = await self._session.scalars(
            select(PromotionRow)
            .where(PromotionRow.expired_at.is_(None), PromotionRow.valid_until <= now)
            .order_by(PromotionRow.valid_until)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return [DuePromotion(r.tenant_id, r.promotion_id, r.product_id) for r in rows]

"""SQL implementation of the `MenuReader` port. Every query filters by `tenant_id` (SAD 8.2)."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from catalog_service.domain.menu import Complement, MenuItem, Promotion
from catalog_service.infrastructure.models import (
    Category,
    ComplementRule,
    ItemAlias,
    MenuItemRow,
    PromotionRow,
)


def _utc(value: datetime | None) -> datetime | None:
    """PostgreSQL returns aware values; SQLite (tests) returns naive values stored as UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class SqlMenuReader:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def items_by_ids(self, tenant_id: str, product_ids: Sequence[str]) -> list[MenuItem]:
        if not product_ids:
            return []
        query = self._item_query(tenant_id).where(MenuItemRow.product_id.in_(list(product_ids)))
        return await self._load(tenant_id, query)

    async def items_page(self, tenant_id: str, after: str | None, limit: int) -> list[MenuItem]:
        query = self._item_query(tenant_id)
        if after is not None:
            query = query.where(MenuItemRow.product_id > after)
        query = query.order_by(MenuItemRow.product_id).limit(limit)
        return await self._load(tenant_id, query)

    @staticmethod
    def _item_query(tenant_id: str) -> Select:
        return (
            select(MenuItemRow, Category.name)
            .join(
                Category,
                (Category.tenant_id == MenuItemRow.tenant_id)
                & (Category.category_id == MenuItemRow.category_id),
            )
            .where(MenuItemRow.tenant_id == tenant_id)
        )

    async def _load(self, tenant_id: str, query: Select) -> list[MenuItem]:
        rows = (await self._session.execute(query)).all()
        ids = [row.product_id for row, _ in rows]
        if not ids:
            return []

        aliases: dict[str, list[str]] = defaultdict(list)
        alias_rows = await self._session.scalars(
            select(ItemAlias)
            .where(ItemAlias.tenant_id == tenant_id, ItemAlias.product_id.in_(ids))
            .order_by(ItemAlias.product_id, ItemAlias.position, ItemAlias.alias)
        )
        for alias in alias_rows:
            aliases[alias.product_id].append(alias.alias)

        promotions: dict[str, list[Promotion]] = defaultdict(list)
        promotion_rows = await self._session.scalars(
            select(PromotionRow).where(
                PromotionRow.tenant_id == tenant_id,
                PromotionRow.product_id.in_(ids),
                PromotionRow.expired_at.is_(None),
            )
        )
        for promotion in promotion_rows:
            promotions[promotion.product_id].append(
                Promotion(
                    promotion_id=promotion.promotion_id,
                    discount=promotion.discount,
                    valid_from=_utc(promotion.valid_from),
                    valid_until=_utc(promotion.valid_until),  # type: ignore[arg-type]
                )
            )

        complements: dict[str, list[Complement]] = defaultdict(list)
        complement_rows = await self._session.scalars(
            select(ComplementRule).where(
                ComplementRule.tenant_id == tenant_id, ComplementRule.product_id.in_(ids)
            )
        )
        for rule in complement_rows:
            complements[rule.product_id].append(
                Complement(product_id=rule.complement_product_id, priority=rule.priority)
            )

        return [
            MenuItem(
                product_id=row.product_id,
                name=row.name,
                category=category_name,
                price=row.price,
                is_available=row.is_available,
                description=row.description or "",
                aliases=tuple(aliases[row.product_id]),
                promotions=tuple(promotions[row.product_id]),
                complements=tuple(complements[row.product_id]),
            )
            for row, category_name in rows
        ]

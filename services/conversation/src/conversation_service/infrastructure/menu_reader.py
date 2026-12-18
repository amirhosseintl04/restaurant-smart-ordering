"""SQL `MenuReader` over the menu projection for the suggestion engine (SAD 8.3, 9.4).

Every query filters by `tenant_id` (SAD 8.2) through `SqlProjectionRepository.select_items`.
Only items whose descriptive facts arrived (`item_at`) are returned.
"""

from collections.abc import Collection, Sequence
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conversation_service.domain.menu_projection import ProjectedItem
from conversation_service.domain.suggestions import Complement, MenuProduct, Promotion
from conversation_service.infrastructure.projection_models import MenuProjectionRow
from conversation_service.infrastructure.projection_repository import (
    SqlProjectionRepository,
    _to_item,
)


def _product(item: ProjectedItem) -> MenuProduct:
    promo = item.active_promotion
    return MenuProduct(
        product_id=item.product_id,
        name=item.name,
        is_available=item.is_available,
        complements=tuple(Complement(c.product_id, c.priority) for c in item.complements),
        promotion=Promotion(promo.promotion_id, promo.discount) if promo else None,
    )


class SqlMenuReader:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get_products(
        self, tenant_id: str, product_ids: Collection[str]
    ) -> Sequence[MenuProduct]:
        if not product_ids:
            return []
        async with self._sessions() as session:
            repo = SqlProjectionRepository(session)
            query = repo.select_items(tenant_id).where(
                MenuProjectionRow.product_id.in_(sorted(product_ids))
            )
            rows = await session.scalars(query.order_by(MenuProjectionRow.product_id))
            return [_product(_to_item(row)) for row in rows]

    async def list_promoted(self, tenant_id: str) -> Sequence[MenuProduct]:
        now = datetime.now(UTC)
        async with self._sessions() as session:
            repo = SqlProjectionRepository(session)
            query = repo.select_items(tenant_id).where(
                MenuProjectionRow.active_promotion.is_not(None)
            )
            rows = await session.scalars(query.order_by(MenuProjectionRow.product_id))
            items = [_to_item(row) for row in rows]
        return [
            _product(i)
            for i in items
            if i.active_promotion and i.active_promotion.valid_until > now
        ]

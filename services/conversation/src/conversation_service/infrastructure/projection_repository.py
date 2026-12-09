"""SQL implementation of `ProjectionRepository`; every query filters by `tenant_id` (SAD 8.2).

`select_items` is the tenant-filtered query helper for retrieval (I2-04) and suggestions
(I2-06): they add their own ordering, vector distance or trigram conditions to it.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conversation_service.application.projection import ProjectionRepository
from conversation_service.domain.menu_projection import ActivePromotion, Complement, ProjectedItem
from conversation_service.infrastructure.projection_models import MenuProjectionRow


def _utc(value: datetime | None) -> datetime | None:
    # SQLite returns naive datetimes; they were stored as UTC.
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _to_item(row: MenuProjectionRow) -> ProjectedItem:
    promo: dict[str, Any] | None = row.active_promotion
    return ProjectedItem(
        tenant_id=row.tenant_id,
        product_id=row.product_id,
        name=row.name,
        aliases=tuple(row.aliases or ()),
        description=row.description,
        category=row.category,
        display_price=row.display_price,
        is_available=row.is_available,
        active_promotion=(
            ActivePromotion(
                promo["promotion_id"],
                int(promo["discount"]),
                _utc(datetime.fromisoformat(promo["valid_until"])),  # type: ignore[arg-type]
            )
            if promo
            else None
        ),
        complements=tuple(Complement(c["product_id"], int(c["priority"])) for c in row.complements),
        search_text=row.search_text,
        embedding_source_hash=row.embedding_source_hash,
        item_at=_utc(row.item_at),
        availability_at=_utc(row.availability_at),
        promotion_at=_utc(row.promotion_at),
    )


def _promotion_json(promo: ActivePromotion | None) -> dict[str, Any] | None:
    if promo is None:
        return None
    return {
        "promotion_id": promo.promotion_id,
        "discount": promo.discount,
        "valid_until": promo.valid_until.isoformat(),
    }


class SqlProjectionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._db = session

    def select_items(
        self, tenant_id: str, *, retrievable_only: bool = True, available_only: bool = False
    ) -> Select[tuple[MenuProjectionRow]]:
        """Rows of one tenant; by default only items whose descriptive facts have arrived."""
        query = select(MenuProjectionRow).where(MenuProjectionRow.tenant_id == tenant_id)
        if retrievable_only:
            query = query.where(MenuProjectionRow.item_at.is_not(None))
        if available_only:
            query = query.where(MenuProjectionRow.is_available.is_(True))
        return query

    async def _row(self, tenant_id: str, product_id: str) -> MenuProjectionRow | None:
        return await self._db.scalar(
            select(MenuProjectionRow).where(
                MenuProjectionRow.tenant_id == tenant_id,
                MenuProjectionRow.product_id == product_id,
            )
        )

    async def get(self, tenant_id: str, product_id: str) -> ProjectedItem | None:
        row = await self._row(tenant_id, product_id)
        return _to_item(row) if row else None

    async def get_items(
        self, tenant_id: str, product_ids: Sequence[str]
    ) -> dict[str, ProjectedItem]:
        if not product_ids:
            return {}
        rows = await self._db.scalars(
            self.select_items(tenant_id, retrievable_only=False).where(
                MenuProjectionRow.product_id.in_(list(product_ids))
            )
        )
        return {row.product_id: _to_item(row) for row in rows}

    async def save(self, item: ProjectedItem, embedding: list[float] | None = None) -> None:
        row = await self._row(item.tenant_id, item.product_id)
        if row is None:
            row = MenuProjectionRow(tenant_id=item.tenant_id, product_id=item.product_id)
            self._db.add(row)
        row.name = item.name
        row.aliases = list(item.aliases)
        row.description = item.description
        row.category = item.category
        row.display_price = item.display_price
        row.is_available = item.is_available
        row.active_promotion = _promotion_json(item.active_promotion)
        row.complements = [
            {"product_id": c.product_id, "priority": c.priority} for c in item.complements
        ]
        row.search_text = item.search_text
        if embedding is not None:
            row.embedding = embedding
        row.embedding_source_hash = item.embedding_source_hash
        row.item_at = item.item_at
        row.availability_at = item.availability_at
        row.promotion_at = item.promotion_at
        await self._db.flush()

    async def list_stale_ids(self, tenant_id: str, not_after: datetime) -> list[str]:
        """Rows whose newest fact is not newer than `not_after` (compared in Python, because
        SQLite stores naive datetimes)."""
        rows = await self._db.scalars(self.select_items(tenant_id, retrievable_only=False))
        stale: list[str] = []
        for row in rows:
            facts = [
                f
                for f in (_utc(row.item_at), _utc(row.availability_at), _utc(row.promotion_at))
                if f
            ]
            if not facts or max(facts) <= not_after:
                stale.append(row.product_id)
        return stale

    async def delete(self, tenant_id: str, product_ids: Sequence[str]) -> int:
        result = await self._db.execute(
            delete(MenuProjectionRow).where(
                MenuProjectionRow.tenant_id == tenant_id,
                MenuProjectionRow.product_id.in_(list(product_ids)),
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def count(self, tenant_id: str) -> int:
        return int(
            await self._db.scalar(
                select(func.count())
                .select_from(MenuProjectionRow)
                .where(MenuProjectionRow.tenant_id == tenant_id)
            )
            or 0
        )


def sql_unit_of_work(sessions: async_sessionmaker[AsyncSession]):  # noqa: ANN201
    """A `ProjectionUnitOfWork`: one transaction per `async with`."""

    @asynccontextmanager
    async def unit() -> AsyncIterator[ProjectionRepository]:
        async with sessions() as session, session.begin():
            yield SqlProjectionRepository(session)

    return unit

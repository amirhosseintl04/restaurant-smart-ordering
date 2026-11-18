"""SQL adapter of the `AggregateStore` port (SAD 8.1, 8.2).

Each write is a single `INSERT ... ON CONFLICT DO UPDATE`, so two consumer replicas adding to
the same row never lose an increment. PostgreSQL and SQLite (unit tests) share the syntax.
"""

from datetime import date
from typing import Any

from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from analytics_service.domain.aggregates import SaleRecord
from analytics_service.infrastructure.models import DailySales, EventCounter


class SqlAggregateStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _insert(self, model: type) -> Any:
        dialect = self._session.get_bind().dialect.name
        if dialect == "postgresql":
            return postgresql.insert(model)
        if dialect == "sqlite":
            return sqlite.insert(model)
        raise RuntimeError(f"unsupported database dialect: {dialect}")

    async def increment_event(self, tenant_id: str, day: date, event_type: str) -> None:
        statement = self._insert(EventCounter).values(
            tenant_id=tenant_id, day=day, event_type=event_type, count=1
        )
        statement = statement.on_conflict_do_update(
            index_elements=["tenant_id", "day", "event_type"],
            set_={"count": EventCounter.count + 1},
        )
        await self._session.execute(statement)

    async def add_sale(self, tenant_id: str, day: date, sale: SaleRecord) -> None:
        statement = self._insert(DailySales).values(
            tenant_id=tenant_id, day=day, orders=sale.orders, revenue=sale.revenue
        )
        statement = statement.on_conflict_do_update(
            index_elements=["tenant_id", "day"],
            set_={
                "orders": DailySales.orders + statement.excluded.orders,
                "revenue": DailySales.revenue + statement.excluded.revenue,
            },
        )
        await self._session.execute(statement)

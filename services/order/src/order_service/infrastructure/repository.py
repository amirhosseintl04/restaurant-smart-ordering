"""SQL implementation of the Order stores. Every query filters by `tenant_id` (SAD 8.2)."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import delete, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from order_service.application.ports import IdempotencyRecord
from order_service.domain.order import Order, OrderLine
from order_service.domain.status import OrderStatus, StatusChange
from order_service.domain.tenant import TenantState, TenantStatus
from order_service.infrastructure.models import (
    IdempotencyKeyRow,
    OrderItemRow,
    OrderRow,
    OrderStatusHistoryRow,
    TenantStatusRow,
)


def utc(value: datetime) -> datetime:
    """PostgreSQL returns aware values; SQLite (tests) returns naive values stored as UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _to_order(row: OrderRow, items: Sequence[OrderItemRow]) -> Order:
    return Order(
        order_id=row.order_id,
        status=OrderStatus(row.status),
        lines=tuple(
            OrderLine(item.product_id, item.name, item.qty, item.unit_price)
            for item in sorted(items, key=lambda item: item.position)
        ),
        customer_ref=row.customer_ref,
        customer_id=row.customer_id,
        created_at=utc(row.created_at),
        updated_at=utc(row.updated_at),
        version=row.version,
    )


class SqlOrderStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # Reads --------------------------------------------------------------------------------

    async def get(self, tenant_id: str, order_id: str) -> Order | None:
        row = await self._session.scalar(
            select(OrderRow).where(OrderRow.tenant_id == tenant_id, OrderRow.order_id == order_id)
        )
        if row is None:
            return None
        items = await self._items(tenant_id, [order_id])
        return _to_order(row, items[order_id])

    async def page(
        self,
        tenant_id: str,
        status: OrderStatus | None,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Order]:
        """Oldest first (a work queue), keyset on `(created_at, order_id)` (SAD 11.1)."""
        query = select(OrderRow).where(OrderRow.tenant_id == tenant_id)
        if status is not None:
            query = query.where(OrderRow.status == status.value)
        if after is not None:
            query = query.where(tuple_(OrderRow.created_at, OrderRow.order_id) > after)
        query = query.order_by(OrderRow.created_at, OrderRow.order_id).limit(limit)
        rows = list(await self._session.scalars(query))
        items = await self._items(tenant_id, [row.order_id for row in rows])
        return [_to_order(row, items[row.order_id]) for row in rows]

    async def _items(
        self, tenant_id: str, order_ids: Sequence[str]
    ) -> dict[str, list[OrderItemRow]]:
        result: dict[str, list[OrderItemRow]] = defaultdict(list)
        if not order_ids:
            return result
        rows = await self._session.scalars(
            select(OrderItemRow).where(
                OrderItemRow.tenant_id == tenant_id, OrderItemRow.order_id.in_(list(order_ids))
            )
        )
        for row in rows:
            result[row.order_id].append(row)
        return result

    # Writes -------------------------------------------------------------------------------

    async def add(self, tenant_id: str, order: Order, change: StatusChange | None) -> None:
        self._session.add(
            OrderRow(
                tenant_id=tenant_id,
                order_id=order.order_id,
                customer_ref=order.customer_ref,
                customer_id=order.customer_id,
                status=order.status.value,
                total=order.total,
                version=order.version,
                created_at=order.created_at,
                updated_at=order.updated_at,
            )
        )
        # No ORM relationships, so the unit of work does not order the inserts: write the
        # parent row first, or PostgreSQL rejects the child rows' foreign keys.
        await self._session.flush()
        self._add_items(tenant_id, order.order_id, order.lines)
        self._session.add(
            OrderStatusHistoryRow(
                tenant_id=tenant_id,
                order_id=order.order_id,
                from_status=change.from_status.value if change else None,
                to_status=order.status.value,
                actor=change.actor.value if change else "customer",
                reason=change.reason if change else None,
                changed_at=order.created_at,
            )
        )
        await self._session.flush()

    async def replace_lines(
        self, tenant_id: str, order: Order, lines: Sequence[OrderLine], now: datetime
    ) -> bool:
        """Store new lines if the order is still `CREATED` at `order.version`.

        Returns False when another request changed the order since it was read (optimistic
        concurrency); nothing is written then.
        """
        result = await self._session.execute(
            update(OrderRow)
            .where(
                OrderRow.tenant_id == tenant_id,
                OrderRow.order_id == order.order_id,
                OrderRow.version == order.version,
                OrderRow.status == OrderStatus.CREATED.value,
            )
            .values(
                total=sum(line.subtotal for line in lines),
                version=OrderRow.version + 1,
                updated_at=now,
            )
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            return False
        await self._session.execute(
            delete(OrderItemRow).where(
                OrderItemRow.tenant_id == tenant_id, OrderItemRow.order_id == order.order_id
            )
        )
        self._add_items(tenant_id, order.order_id, lines)
        await self._session.flush()
        return True

    def _add_items(self, tenant_id: str, order_id: str, lines: Sequence[OrderLine]) -> None:
        for position, line in enumerate(lines):
            self._session.add(
                OrderItemRow(
                    tenant_id=tenant_id,
                    order_id=order_id,
                    product_id=line.product_id,
                    position=position,
                    name=line.name,
                    qty=line.qty,
                    unit_price=line.unit_price,
                )
            )


class SqlIdempotencyStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, tenant_id: str, key: str) -> IdempotencyRecord | None:
        row = await self._session.scalar(
            select(IdempotencyKeyRow).where(
                IdempotencyKeyRow.tenant_id == tenant_id, IdempotencyKeyRow.key == key
            )
        )
        if row is None:
            return None
        return IdempotencyRecord(row.operation, row.order_id, row.request_hash, row.response_body)

    def add(self, tenant_id: str, key: str, record: IdempotencyRecord, now: datetime) -> None:
        self._session.add(
            IdempotencyKeyRow(
                tenant_id=tenant_id,
                key=key,
                operation=record.operation,
                order_id=record.order_id,
                request_hash=record.request_hash,
                response_body=record.response_body,
                created_at=now,
            )
        )


class SqlTenantStatusStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, tenant_id: str) -> TenantState | None:
        row = await self._session.get(TenantStatusRow, tenant_id)
        if row is None:
            return None
        return TenantState(TenantStatus(row.status), utc(row.changed_at), row.reason)

    async def put(self, tenant_id: str, state: TenantState) -> None:
        row = await self._session.get(TenantStatusRow, tenant_id)
        if row is None:
            self._session.add(
                TenantStatusRow(
                    tenant_id=tenant_id,
                    status=state.status.value,
                    reason=state.reason,
                    changed_at=state.changed_at,
                )
            )
        else:
            row.status = state.status.value
            row.reason = state.reason
            row.changed_at = state.changed_at
        await self._session.flush()

"""Ports of the Order use cases: storage (one unit of work per transaction) and Catalog."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self

from order_service.domain.order import Order, OrderLine, Quote, RequestedItem
from order_service.domain.status import OrderStatus, StatusChange
from order_service.domain.tenant import TenantState
from platform_lib.envelope import EventEnvelope


class CatalogUnavailableError(Exception):
    """Catalog did not answer within 2 s, is unreachable or answered nonsense (SAD 6.3)."""


class ConcurrentWriteError(Exception):
    """The transaction lost a race (e.g. the same `Idempotency-Key` committed first)."""


class PriceQuoter(Protocol):
    """`POST /internal/catalog/price-quote` (SAD 10.1 step 10, `catalog.yaml`)."""

    async def quote(self, tenant_id: str, items: Sequence[RequestedItem]) -> Quote: ...


@dataclass(frozen=True)
class IdempotencyRecord:
    operation: str
    order_id: str
    request_hash: str
    response_body: dict[str, Any]


class OrderStore(Protocol):
    async def get(self, tenant_id: str, order_id: str) -> Order | None: ...

    async def page(
        self,
        tenant_id: str,
        status: OrderStatus | None,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[Order]: ...

    async def add(self, tenant_id: str, order: Order, change: StatusChange | None) -> None: ...

    async def replace_lines(
        self, tenant_id: str, order: Order, lines: Sequence[OrderLine], now: datetime
    ) -> bool: ...


class IdempotencyStore(Protocol):
    async def get(self, tenant_id: str, key: str) -> IdempotencyRecord | None: ...

    def add(self, tenant_id: str, key: str, record: IdempotencyRecord, now: datetime) -> None: ...


class TenantStore(Protocol):
    async def get(self, tenant_id: str) -> TenantState | None: ...

    async def put(self, tenant_id: str, state: TenantState) -> None: ...


class UnitOfWork(Protocol):
    """One database transaction. Leaving the block without `commit()` rolls back."""

    orders: OrderStore
    keys: IdempotencyStore
    tenants: TenantStore

    def publish(self, envelope: EventEnvelope) -> None:
        """Stage an event in the outbox of this transaction (SAD 6.3, ADR-10)."""

    async def commit(self) -> None:
        """Commit; raises `ConcurrentWriteError` on a unique-key race."""

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

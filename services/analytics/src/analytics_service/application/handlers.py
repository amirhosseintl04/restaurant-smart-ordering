"""Event handlers of the Analytics consumer (SAD 5.2, 6.3, 7.3).

Each handler runs inside `platform_lib.outbox.process_once`, so its changes and the
`processed_events` row commit in one transaction and a redelivered event changes nothing. A
handler never commits and never acknowledges: a failure propagates to the consumer runner,
which republishes the message to its retry queue with publisher confirms before acking
(F1-17).
"""

from collections.abc import Callable
from datetime import date
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from analytics_service.domain.aggregates import (
    COUNTED_EVENT_TYPES,
    ORDER_CREATED,
    SaleRecord,
    report_day,
    sale_from_order_created,
)
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import EventHandler


class AggregateStore(Protocol):
    """Port to the aggregate tables; every write is scoped by `tenant_id` (SAD 8.2)."""

    async def increment_event(self, tenant_id: str, day: date, event_type: str) -> None: ...

    async def add_sale(self, tenant_id: str, day: date, sale: SaleRecord) -> None: ...


StoreFactory = Callable[[AsyncSession], AggregateStore]


def build_handlers(store_factory: StoreFactory) -> dict[str, EventHandler]:
    """One handler per counted event type, keyed by `event_type`."""

    def counter(event_type: str) -> EventHandler:
        async def handle(session: AsyncSession, envelope: EventEnvelope) -> None:
            store = store_factory(session)
            day = report_day(envelope.occurred_at)
            if event_type == ORDER_CREATED:
                # Validated before any write, so a bad payload leaves nothing behind.
                sale = sale_from_order_created(envelope.data)
                await store.add_sale(envelope.tenant_id, day, sale)
            await store.increment_event(envelope.tenant_id, day, event_type)

        handle.__name__ = f"on_{event_type}"
        return handle

    return {event_type: counter(event_type) for event_type in sorted(COUNTED_EVENT_TYPES)}

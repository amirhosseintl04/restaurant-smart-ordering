"""Handlers of the `order.q` consumer: `restaurant.*` events (SAD 6.2, 7.3; ADR-16 G1).

Each handler runs inside `platform_lib.outbox.process_once`, so its change and the
`processed_events` row commit together and a redelivered event changes nothing. A handler
never commits; a failure goes to the retry queues and finally the DLQ.
"""

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from order_service.application.ports import TenantStore
from order_service.domain.tenant import TenantState, TenantStatus, apply_fact
from platform_lib.envelope import EventEnvelope
from platform_lib.logs import get_logger
from platform_lib.outbox import EventHandler

logger = get_logger(__name__)

TenantStoreFactory = Callable[[AsyncSession], TenantStore]


class _RestaurantData(BaseModel):
    """The fields Order needs; unknown fields are ignored (SAD 7.4 rule 1)."""

    model_config = ConfigDict(extra="ignore")

    restaurant_id: str = Field(min_length=1)
    reason: str | None = None


def _restaurant_data(envelope: EventEnvelope) -> _RestaurantData:
    data = _RestaurantData.model_validate(envelope.data)
    if data.restaurant_id != envelope.tenant_id:
        raise ValueError("data.restaurant_id must equal the envelope tenant_id")
    return data


def build_handlers(store_factory: TenantStoreFactory) -> dict[str, EventHandler]:
    async def apply(session: AsyncSession, envelope: EventEnvelope, fact: TenantState) -> None:
        store = store_factory(session)
        state = apply_fact(await store.get(envelope.tenant_id), fact)
        if state is None:
            logger.info("tenant_status_stale_event_ignored", event_type=envelope.event_type)
            return
        await store.put(envelope.tenant_id, state)
        logger.info("tenant_status_changed", status=state.status.value)

    async def on_restaurant_registered(session: AsyncSession, envelope: EventEnvelope) -> None:
        _restaurant_data(envelope)
        await apply(session, envelope, TenantState(TenantStatus.ACTIVE, envelope.occurred_at))

    async def on_restaurant_suspended(session: AsyncSession, envelope: EventEnvelope) -> None:
        data = _restaurant_data(envelope)
        fact = TenantState(TenantStatus.SUSPENDED, envelope.occurred_at, data.reason)
        await apply(session, envelope, fact)

    return {
        "RestaurantRegistered": on_restaurant_registered,
        "RestaurantSuspended": on_restaurant_suspended,
    }

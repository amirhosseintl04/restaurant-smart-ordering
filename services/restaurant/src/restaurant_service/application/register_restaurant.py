"""Use case: register a restaurant and publish `RestaurantRegistered` (SAD 6.3, 7.2, ADR-10).

The restaurant row and the outbox row commit in one transaction, so the event is sent if and
only if the restaurant exists. The admin endpoint that calls this comes in a later iteration.
"""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from platform_lib.envelope import EventEnvelope
from platform_lib.logs import get_logger
from platform_lib.outbox import add_to_outbox
from restaurant_service.domain.restaurant import REGISTERED_EVENT_TYPE, Restaurant, register
from restaurant_service.infrastructure.models import Outbox, RestaurantRow

PRODUCER = "restaurant-service"

logger = get_logger(__name__)


async def register_restaurant(
    sessions: async_sessionmaker[AsyncSession],
    *,
    name: str,
    plan: str,
    restaurant_id: str | None = None,
    correlation_id: str | None = None,
) -> Restaurant:
    restaurant = register(name, plan, restaurant_id)
    envelope = EventEnvelope.new(
        event_type=REGISTERED_EVENT_TYPE,
        data=restaurant.registered_event_data(),
        producer=PRODUCER,
        tenant_id=restaurant.tenant_id,
        correlation_id=correlation_id,
    )
    async with sessions() as session, session.begin():
        session.add(
            RestaurantRow(
                id=restaurant.id,
                name=restaurant.name,
                plan=restaurant.plan,
                status=restaurant.status.value,
            )
        )
        add_to_outbox(session, Outbox, envelope)
    logger.info(
        "restaurant_registered",
        restaurant_id=restaurant.id,
        tenant_id=restaurant.tenant_id,
        event_id=str(envelope.event_id),
    )
    return restaurant

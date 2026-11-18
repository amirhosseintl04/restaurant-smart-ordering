"""Order event handlers (SAD 5.2, 6.3, 7.2; backlog I1-11).

Each handler runs inside `platform_lib.outbox.process_once`, called by the consumer runner:
the `deliveries` row and the `processed_events` row commit together, so a redelivered event
records no second delivery and writes no second log line. A handler never commits, never
acks and never publishes; a failure propagates to the runner, which republishes the message
to its retry queue with publisher confirms before acking it (F1-17).

Iteration 1 writes a structured `would_notify` log line instead of calling the Bale API.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from notification_service.domain.notices import (
    HANDLED_EVENT_TYPES,
    DeliveryStatus,
    Notice,
    plan_notice,
)
from notification_service.infrastructure.models import Delivery
from platform_lib.envelope import EventEnvelope
from platform_lib.logs import get_logger
from platform_lib.outbox import EventHandler

logger = get_logger(__name__)


async def notify_order_event(session: AsyncSession, envelope: EventEnvelope) -> Notice:
    """Record one delivery for the event and log what would be sent."""
    notice = plan_notice(envelope.event_type, envelope.data)
    session.add(
        Delivery(
            tenant_id=envelope.tenant_id,
            event_id=envelope.event_id,
            event_type=envelope.event_type,
            order_id=notice.order_id,
            recipient_kind=notice.recipient.value,
            status=DeliveryStatus.LOGGED.value,
        )
    )
    await session.flush()
    # correlation_id, tenant_id and event_id come from the context bound by process_once.
    logger.info(
        "would_notify",
        event_type=notice.event_type,
        order_id=notice.order_id,
        recipient_kind=notice.recipient.value,
        status=DeliveryStatus.LOGGED.value,
    )
    return notice


async def _handle(session: AsyncSession, envelope: EventEnvelope) -> None:
    await notify_order_event(session, envelope)


def order_event_handlers() -> dict[str, EventHandler]:
    """The handler map for `run_consumer`: one entry per order event Notification handles."""
    return dict.fromkeys(HANDLED_EVENT_TYPES, _handle)

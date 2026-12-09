"""Periodic promotion expiry (I2-03a; SAD 6.3, 9.4; ADR-16 E14).

A supervised background task of the web process: every interval it expires the promotions whose
`valid_until` has passed and that are still marked active, and stages `PromotionExpired` for
each in the same transaction, so the event is published once. Pricing ignores promotions
outside their window independently of this task (`domain.menu.Promotion.is_active`).
"""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from catalog_service.application.commands import expire_due_promotions
from catalog_service.application.use_cases import Clock
from catalog_service.infrastructure.writer import SqlMenuWriter, outbox_publisher
from platform_lib.background import Supervisor
from platform_lib.context import bound_context, new_correlation_id
from platform_lib.lifecycle import wait_or_stop
from platform_lib.logs import get_logger

logger = get_logger(__name__)


async def expire_once(sessions: async_sessionmaker[AsyncSession], now: datetime) -> int:
    """One tick: returns how many promotions were expired."""
    with bound_context(correlation_id=new_correlation_id()):
        async with sessions() as session, session.begin():
            result = await expire_due_promotions(
                SqlMenuWriter(session), outbox_publisher(session), now
            )
        for due in result.expired:
            logger.info("promotion_expired", tenant_id=due.tenant_id, promotion_id=due.promotion_id)
        return len(result.expired)


def expiry_supervisor(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    interval_s: float,
    *,
    enabled: bool = True,
) -> Supervisor:
    async def run(stop) -> None:  # noqa: ANN001 - asyncio.Event
        while not stop.is_set():
            await expire_once(sessions, clock())
            await wait_or_stop(stop, interval_s)

    return Supervisor("catalog-promotion-expiry", run, enabled=enabled)

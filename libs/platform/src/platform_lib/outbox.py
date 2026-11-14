"""Transactional outbox and idempotent consumers (SAD 6.3, ADR-10; CLAUDE.md rules 6 and 7).

Each service declares the tables on its own declarative base, so they live in its own database
and its own Alembic migrations:

    class Base(DeclarativeBase): ...
    class Outbox(OutboxMixin, Base): ...                 # publishing services
    class ProcessedEvent(ProcessedEventMixin, Base): ... # consuming services

Publishing: `add_to_outbox(session, Outbox, envelope)` in the same transaction as the business
change; the relay (I1-05) sends unpublished rows and sets `published_at`.

Consuming: `process_once(sessions, ProcessedEvent, envelope, handler)` runs the handler and
records the `event_id` in one transaction, so a redelivered event has no second effect.
"""

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, Uuid, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from platform_lib.context import bound_context
from platform_lib.envelope import EventEnvelope
from platform_lib.logs import get_logger
from platform_lib.topology import routing_key_for

JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")

logger = get_logger(__name__)


class OutboxMixin:
    """Columns of the `outbox` table: one row per event, the full envelope in `payload`."""

    __tablename__ = "outbox"

    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(100))
    event_version: Mapped[int] = mapped_column(Integer)
    routing_key: Mapped[str] = mapped_column(String(255))
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    correlation_id: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSON_DOCUMENT)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text, default=None)

    @declared_attr.directive
    @classmethod
    def __table_args__(cls) -> tuple:
        # The relay scans unpublished rows oldest first.
        return (Index("ix_outbox_unpublished", "published_at", "created_at"),)


class ProcessedEventMixin:
    """Columns of the `processed_events` table: one row per consumed `event_id`."""

    __tablename__ = "processed_events"

    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(100))
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


def add_to_outbox[T: OutboxMixin](
    session: AsyncSession, model: type[T], envelope: EventEnvelope
) -> T:
    """Stage the event in the caller's transaction; it is sent only if that transaction commits."""
    row = model(
        event_id=envelope.event_id,
        event_type=envelope.event_type,
        event_version=envelope.event_version,
        routing_key=routing_key_for(envelope.event_type),
        tenant_id=envelope.tenant_id,
        correlation_id=envelope.correlation_id,
        payload=envelope.to_json(),
        occurred_at=envelope.occurred_at,
    )
    session.add(row)
    return row


EventHandler = Callable[[AsyncSession, EventEnvelope], Awaitable[None]]


class _AlreadyProcessedError(Exception):
    pass


async def process_once(
    sessions: async_sessionmaker[AsyncSession],
    model: type[ProcessedEventMixin],
    envelope: EventEnvelope,
    handler: EventHandler,
) -> bool:
    """Apply `handler` to the event at most once per `event_id`.

    The `processed_events` row and the handler's changes commit in one transaction. Returns
    True when the handler ran, False for a duplicate. A handler exception rolls back both, so
    the event can be retried. Two concurrent deliveries are serialized by the primary key: the
    loser gets an integrity error on the marker and reports a duplicate.
    """
    with bound_context(
        correlation_id=envelope.correlation_id,
        tenant_id=envelope.tenant_id,
        event_id=str(envelope.event_id),
    ):
        try:
            async with sessions() as session, session.begin():
                seen = await session.scalar(
                    select(model.event_id).where(model.event_id == envelope.event_id)
                )
                if seen is not None:
                    raise _AlreadyProcessedError
                session.add(
                    model(
                        event_id=envelope.event_id,
                        event_type=envelope.event_type,
                        tenant_id=envelope.tenant_id,
                    )
                )
                try:
                    await session.flush()
                except IntegrityError as exc:
                    raise _AlreadyProcessedError from exc
                await handler(session, envelope)
        except _AlreadyProcessedError:
            logger.info("event_duplicate_skipped", event_type=envelope.event_type)
            return False
        logger.info("event_processed", event_type=envelope.event_type)
        return True

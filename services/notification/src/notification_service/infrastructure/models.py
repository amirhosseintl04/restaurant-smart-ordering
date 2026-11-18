"""Tables of `notification_db` (SAD 8.1): `deliveries` and `processed_events`.

`deliveries` is the delivery log of SAD 8.1 and carries `tenant_id` (SAD 8.2). `templates`
arrives with real sending in Iteration 3. Notification publishes nothing, so it has no
`outbox` table (SAD 6.3).
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.outbox import ProcessedEventMixin

ID_LENGTH = 64


class Base(DeclarativeBase):
    pass


class Delivery(Base):
    __tablename__ = "deliveries"
    __table_args__ = (
        UniqueConstraint("event_id", "recipient_kind", name="uq_deliveries_event_recipient"),
        Index("ix_deliveries_tenant_order", "tenant_id", "order_id"),
        CheckConstraint(
            "recipient_kind IN ('staff', 'customer')", name="ck_deliveries_recipient_kind"
        ),
        CheckConstraint("status IN ('logged')", name="ck_deliveries_status"),
    )

    delivery_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    event_type: Mapped[str] = mapped_column(String(100))
    order_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    recipient_kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProcessedEvent(ProcessedEventMixin, Base):
    """Notification consumes `order.*` from `notification.q` (SAD 7.3)."""

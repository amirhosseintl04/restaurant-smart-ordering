"""Tables of `identity_db` (SAD 8.1); migrations in `services/identity/alembic/`.

Every tenant-data table carries `tenant_id` (SAD 8.2 point 4). The outbox comes from
`platform_lib.outbox` (SAD 6.3, ADR-10); Identity publishes `CustomerRegistered` (SAD 4.2).
"""

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.outbox import OutboxMixin


class Base(DeclarativeBase):
    pass


class CustomerRow(Base):
    """A member customer with its channel identity; unique per tenant and channel identity."""

    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "channel", "external_user_id", name="uq_customers_tenant_channel_user"
        ),
    )

    customer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    channel: Mapped[str] = mapped_column(String(32))
    external_user_id: Mapped[str] = mapped_column(String(128))
    display_name: Mapped[str | None] = mapped_column(String(100), default=None)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Outbox(OutboxMixin, Base):
    pass

"""Tables of `identity_db` (SAD 8.1); migrations in `services/identity/alembic/`.

Every tenant-data table carries `tenant_id` (SAD 8.2 point 4). A customer may own several
channel identities; the composite foreign key keeps each identity in its customer's tenant.
The outbox comes from `platform_lib.outbox` (SAD 6.3, ADR-10); Identity publishes
`CustomerRegistered` (SAD 4.2).
"""

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.outbox import OutboxMixin


class Base(DeclarativeBase):
    pass


class CustomerRow(Base):
    """A member customer of one tenant."""

    __tablename__ = "customers"
    __table_args__ = (PrimaryKeyConstraint("tenant_id", "customer_id", name="pk_customers"),)

    tenant_id: Mapped[str] = mapped_column(String(64))
    customer_id: Mapped[str] = mapped_column(String(64))
    display_name: Mapped[str | None] = mapped_column(String(100), default=None)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ChannelIdentityRow(Base):
    """One channel identity of a customer.

    The primary key is the unique key (tenant_id, channel, external_user_id): one channel user
    maps to at most one customer per tenant, while a customer may have several identities.
    """

    __tablename__ = "channel_identities"
    __table_args__ = (
        PrimaryKeyConstraint(
            "tenant_id", "channel", "external_user_id", name="pk_channel_identities"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.customer_id"],
            name="fk_channel_identities_customer",
        ),
        Index("ix_channel_identities_tenant_customer", "tenant_id", "customer_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(32))
    external_user_id: Mapped[str] = mapped_column(String(128))
    customer_id: Mapped[str] = mapped_column(String(64))


class Outbox(OutboxMixin, Base):
    pass

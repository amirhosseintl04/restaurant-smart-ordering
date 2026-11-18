"""SQLAlchemy tables of `restaurant_db` (SAD 8.1).

Iteration 1 holds `restaurants` and `outbox`; `plans`, `subscriptions`, `invoices` and
`api_keys` come with the admin endpoints. `restaurants.id` is the tenant ID itself (SAD 8.2),
so the table needs no separate `tenant_id` column.
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, String, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.outbox import OutboxMixin


class Base(DeclarativeBase):
    pass


class RestaurantRow(Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended')", name="ck_restaurants_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    plan: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Outbox(OutboxMixin, Base):
    pass

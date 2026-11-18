"""Tables of `analytics_db` (SAD 8.1): aggregates only, every table has `tenant_id` (SAD 8.2).

No outbox: Analytics publishes no events (SAD 4.2). `processed_events` makes the consumer
idempotent (SAD 6.3).
"""

from datetime import date

from sqlalchemy import BigInteger, CheckConstraint, Date, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.outbox import ProcessedEventMixin

ID_LENGTH = 64


class Base(DeclarativeBase):
    pass


class EventCounter(Base):
    """Number of events of one type per tenant and UTC day."""

    __tablename__ = "event_counters"
    __table_args__ = (CheckConstraint("count >= 0", name="ck_event_counters_count_non_negative"),)

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(100), primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger)


class DailySales(Base):
    """Orders placed and their revenue (sum of `OrderCreated.total`, Toman) per tenant and day."""

    __tablename__ = "daily_sales"
    __table_args__ = (
        CheckConstraint("orders >= 0", name="ck_daily_sales_orders_non_negative"),
        CheckConstraint("revenue >= 0", name="ck_daily_sales_revenue_non_negative"),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    orders: Mapped[int] = mapped_column(Integer)
    revenue: Mapped[int] = mapped_column(BigInteger)


class ProcessedEvent(ProcessedEventMixin, Base):
    """Consumed `event_id`s of `analytics.q` (SAD 6.3, 7.3)."""

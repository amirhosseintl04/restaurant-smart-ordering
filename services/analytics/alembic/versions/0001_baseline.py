"""Baseline: event_counters, daily_sales and processed_events (SAD 8.1, 8.2, 6.3).

Aggregates only, no personal data. No outbox: Analytics publishes no events (SAD 4.2).

Revision ID: 0001
Revises:
Create Date: 2026-11-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "event_counters",
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "day", "event_type"),
        sa.CheckConstraint("count >= 0", name="ck_event_counters_count_non_negative"),
    )
    op.create_table(
        "daily_sales",
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("orders", sa.Integer(), nullable=False),
        sa.Column("revenue", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "day"),
        sa.CheckConstraint("orders >= 0", name="ck_daily_sales_orders_non_negative"),
        sa.CheckConstraint("revenue >= 0", name="ck_daily_sales_revenue_non_negative"),
    )

    # platform_lib.outbox.ProcessedEventMixin
    op.create_table(
        "processed_events",
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index("ix_processed_events_tenant_id", "processed_events", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_processed_events_tenant_id", table_name="processed_events")
    op.drop_table("processed_events")
    op.drop_table("daily_sales")
    op.drop_table("event_counters")

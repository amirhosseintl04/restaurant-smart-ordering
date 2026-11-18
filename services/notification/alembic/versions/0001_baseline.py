"""Baseline: deliveries and processed_events (SAD 8.1, 8.2, 6.3).

Notification publishes nothing, so there is no outbox table (SAD 6.3).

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
        "deliveries",
        sa.Column("delivery_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("recipient_kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("delivery_id"),
        sa.UniqueConstraint("event_id", "recipient_kind", name="uq_deliveries_event_recipient"),
        sa.CheckConstraint(
            "recipient_kind IN ('staff', 'customer')", name="ck_deliveries_recipient_kind"
        ),
        sa.CheckConstraint("status IN ('logged')", name="ck_deliveries_status"),
    )
    op.create_index("ix_deliveries_tenant_order", "deliveries", ["tenant_id", "order_id"])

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
    op.drop_index("ix_deliveries_tenant_order", table_name="deliveries")
    op.drop_table("deliveries")

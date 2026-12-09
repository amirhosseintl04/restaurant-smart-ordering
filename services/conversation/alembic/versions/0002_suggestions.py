"""Suggestions table (SAD 8.1, 9.4): one row per suggestion shown for an order.

Revision ID: 0002_suggestions
Revises: 0001
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_suggestions"
# The baseline file declares its revision id as "0001" (not "0001_baseline").
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "suggestions",
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("suggestion_id", sa.String(64), nullable=False),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("product_id", sa.String(64), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "suggestion_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["sessions.tenant_id", "sessions.session_id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("type IN ('complement', 'promotion')", name="ck_suggestions_type"),
        sa.CheckConstraint(
            "status IN ('shown', 'accepted', 'declined')", name="ck_suggestions_status"
        ),
    )
    op.create_index("ix_suggestions_order", "suggestions", ["tenant_id", "order_id"])
    op.create_index("ix_suggestions_session", "suggestions", ["tenant_id", "session_id"])


def downgrade() -> None:
    op.drop_index("ix_suggestions_session", table_name="suggestions")
    op.drop_index("ix_suggestions_order", table_name="suggestions")
    op.drop_table("suggestions")

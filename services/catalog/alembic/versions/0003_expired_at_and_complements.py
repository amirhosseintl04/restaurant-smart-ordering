"""Promotion `expired_at` marker and the demo complement rules (I2-03a; SAD 8.3, 9.4; ADR-16).

`promotions.expired_at` is NULL while a promotion is active and is set when `PromotionExpired`
was published, so the expiry task publishes it once. The complement rules of the demo menu
(p_12 -> p_44 priority 1, p_31 priority 2) are inserted only where missing and their priority
is corrected where present, so the migration is idempotent whether or not 0002 created them.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "rest_42"
RULES = [("p_12", "p_44", 1), ("p_12", "p_31", 2)]


def upgrade() -> None:
    op.add_column("promotions", sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True))
    bind = op.get_bind()
    for product_id, complement_id, priority in RULES:
        params = {"t": TENANT, "p": product_id, "c": complement_id, "n": priority}
        exists = bind.execute(
            sa.text(
                "SELECT 1 FROM complement_rules WHERE tenant_id = :t AND product_id = :p"
                " AND complement_product_id = :c"
            ),
            params,
        ).first()
        if exists is not None:
            bind.execute(
                sa.text(
                    "UPDATE complement_rules SET priority = :n WHERE tenant_id = :t"
                    " AND product_id = :p AND complement_product_id = :c"
                ),
                params,
            )
            continue
        items = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM menu_items WHERE tenant_id = :t AND product_id IN (:p, :c)"
            ),
            params,
        ).scalar()
        if items == 2:
            bind.execute(
                sa.text(
                    "INSERT INTO complement_rules"
                    " (tenant_id, product_id, complement_product_id, priority)"
                    " VALUES (:t, :p, :c, :n)"
                ),
                params,
            )


def downgrade() -> None:
    # The rules belong to the seed (0002 removes them); only the column goes.
    op.drop_column("promotions", "expired_at")

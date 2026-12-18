"""Bare aliases «همبر» and «همبرگر» for the chicken burger p_12 of rest_42 (demo task).

Data only and idempotent. The beef burger p_13 keeps its own full-name aliases, so a longer
match («همبرگر گوشت») still wins over the bare alias in the fallback extractor.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "rest_42"
PRODUCT = "p_12"
ALIASES = ["همبر", "همبرگر"]


def upgrade() -> None:
    bind = op.get_bind()
    for alias in ALIASES:
        key = {"tenant_id": TENANT, "product_id": PRODUCT, "alias": alias}
        found = bind.execute(
            sa.text(
                "SELECT 1 FROM item_aliases WHERE tenant_id = :tenant_id "
                "AND product_id = :product_id AND alias = :alias"
            ),
            key,
        ).first()
        if found is None:
            position = bind.execute(
                sa.text(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM item_aliases "
                    "WHERE tenant_id = :tenant_id AND product_id = :product_id"
                ),
                key,
            ).scalar_one()
            bind.execute(
                sa.text(
                    "INSERT INTO item_aliases (tenant_id, product_id, alias, position) "
                    "VALUES (:tenant_id, :product_id, :alias, :position)"
                ),
                {**key, "position": position},
            )


def downgrade() -> None:
    op.get_bind().execute(
        sa.text(
            "DELETE FROM item_aliases WHERE tenant_id = :t AND product_id = :p "
            "AND alias IN (:a0, :a1)"
        ),
        {"t": TENANT, "p": PRODUCT, "a0": ALIASES[0], "a1": ALIASES[1]},
    )

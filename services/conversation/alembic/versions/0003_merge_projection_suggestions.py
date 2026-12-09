"""Merge the menu projection and suggestions branches (I2-03b and I2-06).

Revision ID: 0003_merge
Revises: 0002_menu_projection, 0002_suggestions
Create Date: 2026-12-09

Both revisions descend from the baseline `0001` and touch different tables, so this merge
revision has no operations.
"""

from collections.abc import Sequence

revision: str = "0003_merge"
down_revision: str | Sequence[str] | None = ("0002_menu_projection", "0002_suggestions")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass

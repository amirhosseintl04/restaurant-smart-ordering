"""menu_projection: Conversation's menu read model with embeddings (SAD 8.3, 9.1; ADR-08).

Creates the table, an HNSW index on `embedding` (cosine) and a GIN trigram index on
`search_text`. The vector size is `EMBEDDING_DIM` (environment, default 1024) read when the
migration runs; changing it later means a new migration plus a projection rebuild, because the
stored vectors would no longer match. SQLite (unit tests) gets a JSON column and plain indexes.

Revision ID: 0002_menu_projection
Revises: 0001
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0002_menu_projection"
# The baseline revision id is "0001" (file 0001_baseline.py).
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    from conversation_service.infrastructure.projection_models import embedding_dim

    op.create_table(
        "menu_projection",
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("product_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("aliases", JSON_DOCUMENT, nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", sa.String(100), nullable=False),
        sa.Column("display_price", sa.BigInteger(), nullable=True),
        sa.Column("is_available", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("active_promotion", JSON_DOCUMENT, nullable=True),
        sa.Column("complements", JSON_DOCUMENT, nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column(
            "embedding",
            sa.JSON().with_variant(Vector(embedding_dim()), "postgresql"),
            nullable=True,
        ),
        sa.Column("embedding_source_hash", sa.String(64), nullable=True),
        sa.Column("item_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("availability_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("promotion_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "product_id"),
    )
    # The postgresql_* options are ignored by SQLite, which gets plain indexes.
    op.create_index(
        "ix_menu_projection_embedding_hnsw",
        "menu_projection",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "ix_menu_projection_search_text_trgm",
        "menu_projection",
        ["search_text"],
        postgresql_using="gin",
        postgresql_ops={"search_text": "gin_trgm_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_menu_projection_search_text_trgm", table_name="menu_projection")
    op.drop_index("ix_menu_projection_embedding_hnsw", table_name="menu_projection")
    op.drop_table("menu_projection")

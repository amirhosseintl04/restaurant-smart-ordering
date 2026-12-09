"""`menu_projection`: Conversation's read model of the restaurant menu (SAD 8.3, ADR-05, ADR-08).

One row per `(tenant_id, product_id)`, filled from Catalog events and the snapshot rebuild;
nothing else writes it. Price and availability are display copies of Catalog's facts
(SAD 6.4); the order amount always comes from Order.

`occurred_at` is kept per field group (`item_at`, `availability_at`, `promotion_at`) so an
older event never overwrites a newer fact (ADR-17). A null `item_at` means the item fields
were never received: the row is out of retrieval (see `domain/menu_projection.py`).

The `embedding` column is a pgvector `vector(EMBEDDING_DIM)` on PostgreSQL (JSON on SQLite,
which only unit tests use). The size comes from the `EMBEDDING_DIM` environment variable
(default 1024) when this module is imported and when the migration runs. Changing it after
the table exists needs a new migration and a projection rebuild, because stored vectors
have the old size and embeddings of different models are not comparable.
"""

import os
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, String, Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from conversation_service.infrastructure.models import ID_LENGTH, Base

DEFAULT_EMBEDDING_DIM = 1024


def embedding_dim() -> int:
    return int(os.environ.get("EMBEDDING_DIM") or DEFAULT_EMBEDDING_DIM)


JSON_DOCUMENT = JSON().with_variant(postgresql.JSONB(), "postgresql")
# None must be SQL NULL, not the JSON value null, so "no promotion" is queryable as IS NULL.
NULLABLE_JSON_DOCUMENT = JSON(none_as_null=True).with_variant(
    postgresql.JSONB(none_as_null=True), "postgresql"
)


def embedding_type(dim: int) -> JSON:
    return JSON().with_variant(Vector(dim), "postgresql")  # type: ignore[return-value]


class MenuProjectionRow(Base):
    __tablename__ = "menu_projection"
    __table_args__ = (
        Index(
            "ix_menu_projection_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index(
            "ix_menu_projection_search_text_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    aliases: Mapped[list[str]] = mapped_column(JSON_DOCUMENT, default=list)
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(100), default="")
    display_price: Mapped[int | None] = mapped_column(BigInteger)
    is_available: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # {"promotion_id": str, "discount": int, "valid_until": ISO-8601 UTC} or null
    active_promotion: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON_DOCUMENT)
    # [{"product_id": str, "priority": int}]
    complements: Mapped[list[dict[str, Any]]] = mapped_column(JSON_DOCUMENT, default=list)
    search_text: Mapped[str] = mapped_column(Text, default="")
    embedding: Mapped[list[float] | None] = mapped_column(embedding_type(embedding_dim()))
    embedding_source_hash: Mapped[str | None] = mapped_column(String(64))
    item_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    availability_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    promotion_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

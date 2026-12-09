"""PostgreSQL search queries behind `HybridRetriever` (SAD 9.1, 8.3).

Every query filters by `tenant_id` (SAD 8.2) and `item_at IS NOT NULL`, and keeps unavailable items
(SAD 10.3). PostgreSQL only: `pg_trgm`, pgvector and `string_to_table` (PostgreSQL 14+).

Lexical score: `search_text` is `name | alias | ... | description`. It is split into its parts
and each part is scored with `word_similarity(part, query)` (how much of the part's trigrams
appear in the best matching stretch of the message), so a long description does not dilute the
score of a short name. A part that appears verbatim in the message adds `CONTAINMENT_BOOST`.
The best part wins and the score is capped at 1. This scans the tenant's rows (a menu is
small), so it does not use the GIN trigram index; the vector query uses the HNSW cosine index.
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conversation_service.application.retrieval import Hit

CONTAINMENT_BOOST = 0.2
PART_SEPARATOR = " | "

_LEXICAL_SQL = text(
    """
    SELECT m.product_id, m.name, m.aliases, m.display_price, m.is_available,
           LEAST(1.0, MAX(word_similarity(p.part, :query)
                          + CASE WHEN strpos(:query, p.part) > 0 THEN :boost ELSE 0 END)) AS score
    FROM menu_projection m
    CROSS JOIN LATERAL string_to_table(m.search_text, :separator) AS p(part)
    WHERE m.tenant_id = :tenant_id AND m.item_at IS NOT NULL AND p.part <> ''
    GROUP BY m.product_id, m.name, m.aliases, m.display_price, m.is_available
    HAVING MAX(word_similarity(p.part, :query)) > 0
    ORDER BY score DESC, m.product_id
    LIMIT :limit
    """
)

_VECTOR_SQL = text(
    """
    SELECT product_id, name, aliases, display_price, is_available,
           1 - (embedding <=> CAST(CAST(:vector AS text) AS vector)) AS score
    FROM menu_projection
    WHERE tenant_id = :tenant_id AND item_at IS NOT NULL AND embedding IS NOT NULL
    ORDER BY embedding <=> CAST(CAST(:vector AS text) AS vector), product_id
    LIMIT :limit
    """
)


def _hit(row: Any) -> Hit:
    return Hit(
        product_id=row.product_id,
        name=row.name,
        aliases=tuple(row.aliases or ()),
        display_price=row.display_price,
        is_available=row.is_available,
        score=float(row.score),
    )


class SqlRetrievalRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def lexical(self, tenant_id: str, query: str, limit: int) -> list[Hit]:
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    _LEXICAL_SQL,
                    {
                        "tenant_id": tenant_id,
                        "query": query,
                        "separator": PART_SEPARATOR,
                        "boost": CONTAINMENT_BOOST,
                        "limit": limit,
                    },
                )
            ).all()
        return [_hit(r) for r in rows]

    async def nearest(self, tenant_id: str, vector: Sequence[float], limit: int) -> list[Hit]:
        literal = "[" + ",".join(repr(float(x)) for x in vector) + "]"
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    _VECTOR_SQL,
                    {"tenant_id": tenant_id, "vector": literal, "limit": limit},
                )
            ).all()
        return [_hit(r) for r in rows]

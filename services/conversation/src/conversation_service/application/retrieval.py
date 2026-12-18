"""Hybrid retrieval over the menu projection (SAD 9.1, 9.5, 8.3, 10.3; ADR-07, ADR-08).

Retrieval runs before extraction: the LLM may only choose among the candidate IDs returned
here. Two ranked lists are produced for one tenant and fused:

- lexical: `pg_trgm` similarity between the normalized message and the item's name, aliases
  and description, plus a boost when a name or alias appears verbatim in the message;
- vector: cosine similarity between the embedded message and the stored item embedding.

Fusion is reciprocal rank fusion (RRF, k=60): `score = sum(1 / (k + rank))` over the lists an
item appears in. It needs no score calibration between a trigram score and a cosine value.
Ties are broken by `product_id`, so the order is deterministic.

Minimum score floor: an item enters a list only when its raw score passes the floor of that
list (`lexical_floor`, `vector_floor`). Unrelated messages therefore return few or no
candidates instead of the "nearest" items. The floors are settings of `HybridRetriever`; the
defaults were chosen on the golden set sample menu (`scripts/retrieval_eval.py`) and must be
re-measured when a real embedding model is configured, because cosine values depend on it.

The query text uses `normalize_text(..., number_words=False)`: number words stay as written so
menu names such as «یک نفره» still match; quantities are read later by extraction.
Unavailable items are returned with `is_available=False` so the customer can be told the item
is out today (SAD 10.3). `display_price` is for display only; Order prices from Catalog
(SAD 6.4). If the embedding provider fails, retrieval degrades to lexical only (SAD 9.5).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from conversation_service.application.llm_ports import EmbeddingProvider, LLMError
from conversation_service.domain.normalization import normalize_text
from platform_lib.context import current_correlation_id
from platform_lib.logs import get_logger

logger = get_logger(__name__)

RRF_K = 60
DEFAULT_TOP_K = 8
DEFAULT_LEXICAL_FLOOR = 0.45
DEFAULT_VECTOR_FLOOR = 0.35
POOL_FACTOR = 3  # each list is read this many times deeper than top_k before fusion

MatchedBy = Literal["lexical", "vector", "both"]


@dataclass(frozen=True, slots=True)
class Hit:
    """One item as returned by a single search; `score` is the raw lexical or cosine score."""

    product_id: str
    name: str
    aliases: tuple[str, ...]
    display_price: int | None
    is_available: bool
    score: float


@dataclass(frozen=True, slots=True)
class Candidate:
    product_id: str
    name: str
    aliases: tuple[str, ...]
    display_price: int | None  # display only, never an order amount
    is_available: bool
    trigram_score: float | None
    vector_score: float | None
    rank: int  # 1-based position after fusion
    matched_by: MatchedBy


class MenuRetriever(Protocol):
    async def retrieve(
        self, tenant_id: str, text: str, *, top_k: int = DEFAULT_TOP_K
    ) -> list[Candidate]: ...


class LexicalSearch(Protocol):
    async def lexical(self, tenant_id: str, query: str, limit: int) -> list[Hit]:
        """Best-first hits of one tenant's retrievable items; `score` in 0..1."""
        ...


class VectorSearch(Protocol):
    async def nearest(self, tenant_id: str, vector: Sequence[float], limit: int) -> list[Hit]:
        """Best-first hits by cosine similarity (`1 - cosine distance`)."""
        ...


def fuse(
    lexical: Sequence[Hit], vector: Sequence[Hit], *, top_k: int, k: int = RRF_K
) -> list[Candidate]:
    """Reciprocal rank fusion of two best-first lists. Pure and deterministic.

    Position in each list is the rank (the lists are trusted to be sorted). The result is
    ordered by fused score, then by `product_id`, and cut to `top_k`.
    """
    if top_k <= 0:
        return []
    scores: dict[str, float] = {}
    lex: dict[str, Hit] = {}
    vec: dict[str, Hit] = {}
    for hits, store in ((lexical, lex), (vector, vec)):
        for position, hit in enumerate(hits, start=1):
            if hit.product_id in store:
                continue  # a duplicate keeps its better (earlier) position
            store[hit.product_id] = hit
            scores[hit.product_id] = scores.get(hit.product_id, 0.0) + 1.0 / (k + position)
    ordered = sorted(scores, key=lambda pid: (-scores[pid], pid))[:top_k]
    candidates: list[Candidate] = []
    for rank, pid in enumerate(ordered, start=1):
        lex_hit, vec_hit = lex.get(pid), vec.get(pid)
        base = lex_hit or vec_hit
        assert base is not None
        candidates.append(
            Candidate(
                product_id=pid,
                name=base.name,
                aliases=base.aliases,
                display_price=base.display_price,
                is_available=base.is_available,
                trigram_score=lex_hit.score if lex_hit else None,
                vector_score=vec_hit.score if vec_hit else None,
                rank=rank,
                matched_by="both" if lex_hit and vec_hit else "lexical" if lex_hit else "vector",
            )
        )
    return candidates


class HybridRetriever:
    def __init__(
        self,
        lexical: LexicalSearch,
        vector: VectorSearch,
        embedder: EmbeddingProvider,
        *,
        lexical_floor: float = DEFAULT_LEXICAL_FLOOR,
        vector_floor: float = DEFAULT_VECTOR_FLOOR,
    ) -> None:
        self._lexical = lexical
        self._vector = vector
        self._embedder = embedder
        self._lexical_floor = lexical_floor
        self._vector_floor = vector_floor

    async def retrieve(
        self, tenant_id: str, text: str, *, top_k: int = DEFAULT_TOP_K
    ) -> list[Candidate]:
        query = normalize_text(text, number_words=False)
        if not query or top_k <= 0:
            return []
        pool = top_k * POOL_FACTOR
        found = await self._lexical.lexical(tenant_id, query, pool)
        lexical = [h for h in found if h.score >= self._lexical_floor]
        vector: list[Hit] = []
        try:
            (embedding,) = await self._embedder.embed([query])
        except LLMError as error:
            logger.warning(
                "retrieval_embedding_failed",
                tenant_id=tenant_id,
                correlation_id=current_correlation_id(),
                error=str(error),
            )
        else:
            nearest = await self._vector.nearest(tenant_id, embedding, pool)
            vector = [h for h in nearest if h.score >= self._vector_floor]
        return fuse(lexical, vector, top_k=top_k)

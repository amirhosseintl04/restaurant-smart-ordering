"""Fusion and `HybridRetriever` with fakes (SAD 9.1, 9.5); no database needed."""

import asyncio
import functools

import pytest

from conversation_service.application.llm_ports import LLMError
from conversation_service.application.retrieval import Hit, HybridRetriever, fuse


def run_async(test):
    """Run an async test body with `asyncio.run` (the suite has no asyncio plugin)."""

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


def hit(pid: str, score: float = 0.9, *, available: bool = True) -> Hit:
    return Hit(pid, f"name {pid}", (f"alias {pid}",), 1000, available, score)


def ids(candidates) -> list[str]:
    return [c.product_id for c in candidates]


def test_fuse_empty_lists() -> None:
    assert fuse([], [], top_k=8) == []


def test_fuse_one_list_only_keeps_its_order_and_marks_the_source() -> None:
    result = fuse([hit("b"), hit("a")], [], top_k=8)
    assert ids(result) == ["b", "a"]
    assert [c.rank for c in result] == [1, 2]
    assert {c.matched_by for c in result} == {"lexical"}
    assert result[0].vector_score is None

    only_vector = fuse([], [hit("a", 0.7)], top_k=8)
    assert only_vector[0].matched_by == "vector"
    assert only_vector[0].trigram_score is None and only_vector[0].vector_score == 0.7


def test_fuse_item_in_both_lists_beats_items_in_one() -> None:
    result = fuse([hit("a"), hit("b")], [hit("c"), hit("b")], top_k=8)
    assert ids(result)[0] == "b"
    assert result[0].matched_by == "both"
    assert result[0].trigram_score == 0.9 and result[0].vector_score == 0.9


def test_fuse_ties_break_by_product_id() -> None:
    # "z" is first lexically and "a" first by vector: identical fused scores.
    result = fuse([hit("z")], [hit("a")], top_k=8)
    assert ids(result) == ["a", "z"]


def test_fuse_top_k_cuts_and_ignores_non_positive() -> None:
    lexical = [hit(f"p{i}") for i in range(5)]
    assert ids(fuse(lexical, [], top_k=2)) == ["p0", "p1"]
    assert fuse(lexical, [], top_k=0) == []


def test_fuse_keeps_unavailable_flag() -> None:
    assert fuse([hit("a", available=False)], [], top_k=1)[0].is_available is False


class FakeSearch:
    def __init__(self, hits: list[Hit]) -> None:
        self.hits = hits
        self.queries: list[str] = []

    async def lexical(self, tenant_id: str, query: str, limit: int) -> list[Hit]:
        self.queries.append(query)
        return self.hits

    async def nearest(self, tenant_id: str, vector, limit: int) -> list[Hit]:
        return self.hits


class FakeEmbedder:
    dimension = 2

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.texts: list[str] = []

    async def embed(self, texts):
        self.texts = list(texts)
        if self.fail:
            raise LLMError("down")
        return [[1.0, 0.0] for _ in texts]


@run_async
async def test_retriever_normalizes_without_converting_number_words() -> None:
    lexical, embedder = FakeSearch([]), FakeEmbedder()
    retriever = HybridRetriever(lexical, FakeSearch([]), embedder)
    await retriever.retrieve("t", "يک نفره ۲ تا")
    assert lexical.queries == ["یک نفره 2 تا"]
    assert embedder.texts == ["یک نفره 2 تا"]


@run_async
async def test_retriever_applies_the_score_floors() -> None:
    lexical = FakeSearch([hit("a", 0.9), hit("b", 0.2)])
    vector = FakeSearch([hit("c", 0.8), hit("d", 0.1)])
    retriever = HybridRetriever(
        lexical, vector, FakeEmbedder(), lexical_floor=0.5, vector_floor=0.5
    )
    assert ids(await retriever.retrieve("t", "x")) == ["a", "c"]


@run_async
async def test_retriever_returns_nothing_for_blank_text() -> None:
    retriever = HybridRetriever(FakeSearch([hit("a")]), FakeSearch([hit("a")]), FakeEmbedder())
    assert await retriever.retrieve("t", "  ‌ ") == []


@run_async
async def test_embedding_failure_degrades_to_lexical_and_logs(caplog) -> None:
    retriever = HybridRetriever(
        FakeSearch([hit("a")]), FakeSearch([hit("v")]), FakeEmbedder(fail=True)
    )
    result = await retriever.retrieve("rest_1", "همبرگر")
    assert ids(result) == ["a"]
    assert result[0].matched_by == "lexical"
    assert "retrieval_embedding_failed" in caplog.text


@pytest.mark.parametrize("top_k", [1, 3])
@run_async
async def test_retriever_top_k_is_settable(top_k: int) -> None:
    hits = [hit(f"p{i}") for i in range(5)]
    retriever = HybridRetriever(FakeSearch(hits), FakeSearch([]), FakeEmbedder())
    assert len(await retriever.retrieve("t", "x", top_k=top_k)) == top_k

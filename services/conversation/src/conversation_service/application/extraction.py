"""Extraction of intent and items from one customer message (SAD 9.2, 9.3, 9.5; ADR-07).

Two extractors behind the `Extractor` port:

- `LLMExtractor` asks the LLM for a structured answer whose `product_id` is an enum of the
  retrieved candidate IDs, then validates it (`validate_extraction`). Any `LLMError`, an open
  circuit breaker or an unusable answer falls back to the rule-based extractor (SAD 9.5).
- `RuleBasedExtractor` is deterministic: it matches candidate names and aliases in the text and
  reads quantities next to the mentions. It is the extractor when `LLM_PROVIDER=stub`.

Neither extractor knows prices or availability; the pipeline reads those from the projection
and from Order.
"""

import re
from collections.abc import Sequence
from typing import Any, Protocol

from conversation_service.application.llm_ports import ChatMessage, LLMError, LLMProvider
from conversation_service.application.prompts import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SYSTEM_PROMPT,
    extraction_schema,
    extraction_user_message,
)
from conversation_service.application.retrieval import Candidate
from conversation_service.domain.extraction import (
    ExtractedItem,
    Extraction,
    Intent,
    validate_extraction,
)
from conversation_service.domain.normalization import COUNTERS, NUMBER_WORDS, ZWNJ, normalize_text
from platform_lib.context import current_correlation_id
from platform_lib.logs import get_logger

logger = get_logger(__name__)

PRICE_WORDS = ("چنده", "چقدره", "چقدر", "قیمت")
STATUS_WORDS = ("کجاست", "کجاس", "سفارشم", "کی میرسه")
CANCEL_WORDS = ("کنسل", "لغو")
REMOVE_WORDS = ("حذف",)

_COUNTER = r"(?:تا|دونه|عدد)"
# Quantity before a mention: the last number of the segment, with an optional counter word.
_BEFORE = re.compile(rf"(?<!\w)(\d+)(?:\s*{_COUNTER})?\s*$")
# Quantity after a mention: a counter word, or a bare number closing the phrase.
_AFTER_COUNTED = re.compile(rf"^\s*(\d+)\s*{_COUNTER}(?!\w)")
_AFTER_BARE = re.compile(r"^\s*(\d+)(?=\s*(?:$|[,.?!]|و(?!\w)|با(?!\w)))")


# Words that never name a dish: connectors, verbs, greetings and filler. A run of other words
# is reported as unmatched only right after a quantity or one of the trigger connectors.
_TRIGGERS = frozenset({"با", "و", "هم", "ی"})
_FILLER = frozenset(
    "لطفا لطفاً سلام ممنون مرسی خب خوب فقط دیگه اینم همین ببخشید من ما برام برای برا واسه به از "
    "تو در رو را که اگه اگر آره بله می خوام میخوام میخوایم خوایم خواستم بده بدین بدید بیار بیارید "
    "بفرست سفارش ثبت کن کنید میشه شه میتونم چیزی چیز اینجا الان امشب ناهار شام صبحانه اضافه".split()
)
_QTY_TOKEN = re.compile(
    rf"(?:\d+|{'|'.join(sorted(NUMBER_WORDS, key=len, reverse=True))})(?:{'|'.join(COUNTERS)})?"
)
_COUNTER_TOKENS = frozenset(COUNTERS)
_TOKEN = re.compile(r"\w+|[،,.؟?!؛;:]")


def _unmatched_phrases(text: str, mentions: Sequence[tuple[int, int, Candidate]]) -> list[str]:
    """Item-like phrases no candidate explains: 1 to 3 content words right after a quantity or
    a connector («دو تا قورمه سبزی»). Conservative: other shapes are left alone."""
    phrases: list[str] = []
    run: list[re.Match[str]] = []
    after_trigger = False
    discard = False

    def flush() -> None:
        nonlocal run, discard
        if run and not discard:
            phrases.append(text[run[0].start() : run[-1].end()])
        run, discard = [], False

    for token in _TOKEN.finditer(text):
        word = token.group()
        if any(start <= token.start() < end for start, end, _ in mentions):
            flush()
            after_trigger = False
        elif _QTY_TOKEN.fullmatch(word) or word in _COUNTER_TOKENS or word in _TRIGGERS:
            flush()
            after_trigger = True
        elif word in _FILLER or not word[0].isalnum() and word[0] != "_":
            flush()
            after_trigger = False
        elif run or after_trigger:
            run.append(token)
            discard = discard or len(run) > 3
            after_trigger = False
        else:
            after_trigger = False
    flush()
    return phrases


class Extractor(Protocol):
    async def extract(
        self, tenant_id: str, normalized_text: str, candidates: Sequence[Candidate]
    ) -> Extraction: ...


def _key(text: str) -> str:
    """Comparison form: number words stay as written, half-spaces become spaces."""
    return re.sub(r"\s+", " ", normalize_text(text, number_words=False).replace(ZWNJ, " ")).strip()


def _has_word(text: str, words: Sequence[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text) for w in words)


def is_price_question(text: str) -> bool:
    return _has_word(_key(text), PRICE_WORDS)


def _qty_before(segment: str) -> int | None:
    match = _BEFORE.search(normalize_text(segment))  # number words converted to digits
    return int(match.group(1)) if match else None


def _qty_after(segment: str) -> tuple[int, str] | None:
    """The quantity right after a mention and the segment with that quantity removed."""
    converted = normalize_text(segment)
    for pattern in (_AFTER_COUNTED, _AFTER_BARE):
        match = pattern.search(converted)
        if match:
            return int(match.group(1)), converted[match.end() :]
    return None


def _find_mentions(text: str, candidates: Sequence[Candidate]) -> tuple[list, list[str]]:
    """Non-overlapping `(start, end, candidate)` spans by position, plus ambiguous surfaces.

    Each candidate contributes its longest matching name or alias; longer matches win an
    overlap, so «نوشابه خانواده» beats the alias «نوشابه». Two candidates matching the same
    words with the same length are ambiguous and reported instead of guessed.
    """
    found: list[tuple[int, int, Candidate]] = []
    for candidate in candidates:
        best: tuple[int, int] | None = None
        for surface in {_key(candidate.name), *(_key(a) for a in candidate.aliases)} - {""}:
            for m in re.finditer(rf"(?<!\w){re.escape(surface)}(?!\w)", text):
                if best is None or m.end() - m.start() > best[1] - best[0]:
                    best = (m.start(), m.end())
        if best:
            found.append((*best, candidate))
    found.sort(key=lambda f: (-(f[1] - f[0]), f[2].rank))
    chosen: list[tuple[int, int, Candidate]] = []
    ambiguous: list[str] = []
    for start, end, candidate in found:
        clash = next((c for c in chosen if start < c[1] and end > c[0]), None)
        if clash is None:
            chosen.append((start, end, candidate))
        elif (start, end) == (clash[0], clash[1]):
            ambiguous.append(text[start:end])
    return sorted(chosen, key=lambda f: f[0]), ambiguous


class RuleBasedExtractor:
    """Deterministic extraction from candidate names, aliases and a few Persian keywords."""

    async def extract(
        self, tenant_id: str, normalized_text: str, candidates: Sequence[Candidate]
    ) -> Extraction:
        text = _key(normalized_text)
        mentions, ambiguous = _find_mentions(text, candidates)
        if mentions and _has_word(text, PRICE_WORDS):
            return Extraction(Intent.ASK_INFO, self._items(text, mentions, quantities=False))
        if _has_word(text, STATUS_WORDS):
            return Extraction(Intent.ORDER_STATUS)
        if any(w in text for w in CANCEL_WORDS):  # stems: «کنسلش», «لغوش»
            return Extraction(Intent.CANCEL_ORDER)
        if any(w in text for w in REMOVE_WORDS):
            return Extraction(Intent.REMOVE_ITEM)
        if not mentions:
            return Extraction(Intent.OUT_OF_SCOPE)
        return Extraction(
            Intent.ADD_ITEMS,
            self._items(text, mentions, quantities=True),
            unresolved_mentions=tuple(ambiguous),
            unmatched_mentions=tuple(_unmatched_phrases(text, mentions)),
            confidence=0.9,
        )

    @staticmethod
    def _items(
        text: str, mentions: list[tuple[int, int, Candidate]], *, quantities: bool
    ) -> tuple[ExtractedItem, ...]:
        items: list[ExtractedItem] = []
        cursor = 0  # start of the words not yet read as a quantity
        taken_after = False  # the previous mention already took the number after it
        for index, (start, end, candidate) in enumerate(mentions):
            qty = 1
            if quantities:
                before = text[cursor:start]
                if taken_after:  # drop the quantity that belonged to the previous mention
                    stripped = _qty_after(before)
                    before = stripped[1] if stripped else before
                taken_after = False
                found = _qty_before(before)
                if found is None:
                    next_start = mentions[index + 1][0] if index + 1 < len(mentions) else None
                    after = _qty_after(text[end:next_start])
                    if after is not None:
                        found, taken_after = after[0], True
                qty = found if found is not None else 1
            items.append(ExtractedItem(candidate.product_id, text[start:end], qty))
            cursor = end
        return tuple(items)


class LLMExtractor:
    """Structured LLM extraction over the retrieved candidates, with a rule-based fallback."""

    def __init__(self, llm: LLMProvider, fallback: Extractor, *, timeout: float) -> None:
        self._llm = llm
        self._fallback = fallback
        self._timeout = timeout

    async def extract(
        self, tenant_id: str, normalized_text: str, candidates: Sequence[Candidate]
    ) -> Extraction:
        ids = [c.product_id for c in candidates]
        messages = [
            ChatMessage("system", EXTRACTION_SYSTEM_PROMPT),
            ChatMessage("user", extraction_user_message(normalized_text, candidates)),
        ]
        try:
            result = await self._llm.complete_structured(
                messages,
                extraction_schema(ids),
                timeout=self._timeout,
                prompt_version=EXTRACTION_PROMPT_VERSION,
            )
            return self._validated(result.data, ids)
        except LLMError as error:
            logger.warning(
                "extraction_llm_fallback",
                tenant_id=tenant_id,
                correlation_id=current_correlation_id(),
                reason=str(error),
            )
        return await self._fallback.extract(tenant_id, normalized_text, candidates)

    @staticmethod
    def _validated(data: Any, candidate_ids: Sequence[str]) -> Extraction:
        try:
            return validate_extraction(data, candidate_ids)
        except (KeyError, TypeError, ValueError) as error:
            raise LLMError(f"unusable extraction: {error}") from error

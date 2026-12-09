"""Rule-based suggestion engine and Persian templates (SAD 9.4, 9.5; ADR-07, ADR-16).

Pure Python. The engine only ranks what the menu projection says: it never prices, never
judges availability on its own, and no LLM takes part in the choice (ADR-07). Phrasing uses
fixed templates; amounts shown to the customer come from Order (see the use case).
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum

from conversation_service.domain.chat import persian_number

MAX_PER_REPLY = 1
MAX_PER_ORDER = 2

ACCEPT_ACTION_ID = "accept_suggestion"
DECLINE_ACTION_ID = "decline_suggestion"
ACCEPT_LABEL = "آره، اضافه کن"
DECLINE_LABEL = "نه، ممنون"


class SuggestionType(StrEnum):
    COMPLEMENT = "complement"
    PROMOTION = "promotion"


class SuggestionStatus(StrEnum):
    SHOWN = "shown"
    ACCEPTED = "accepted"
    DECLINED = "declined"


@dataclass(frozen=True, slots=True)
class Complement:
    """A manager-defined complement link; priority 1 is suggested first (catalog.yaml)."""

    product_id: str
    priority: int


@dataclass(frozen=True, slots=True)
class Promotion:
    promotion_id: str
    discount_percent: int


@dataclass(frozen=True, slots=True)
class MenuProduct:
    """A product as the menu projection knows it (SAD 8.3)."""

    product_id: str
    name: str
    is_available: bool
    complements: tuple[Complement, ...] = ()
    promotion: Promotion | None = None


@dataclass(frozen=True, slots=True)
class Candidate:
    product: MenuProduct
    priority: int | None  # best manager priority among the ordered items, None if promo-only

    @property
    def type(self) -> SuggestionType:
        return SuggestionType.PROMOTION if self.product.promotion else SuggestionType.COMPLEMENT


def generate_candidates(
    ordered: Sequence[MenuProduct], pool: Sequence[MenuProduct]
) -> list[Candidate]:
    """Step 1: complements of the ordered items union items with an active promotion.

    `pool` holds the projection rows of the complement products and of the promoted items.
    """
    priorities: dict[str, int] = {}
    for item in ordered:
        for link in item.complements:
            best = priorities.get(link.product_id)
            if best is None or link.priority < best:
                priorities[link.product_id] = link.priority
    seen: set[str] = set()
    candidates: list[Candidate] = []
    for product in pool:
        if product.product_id in seen:
            continue
        priority = priorities.get(product.product_id)
        if priority is None and product.promotion is None:
            continue
        seen.add(product.product_id)
        candidates.append(Candidate(product=product, priority=priority))
    return candidates


def filter_candidates(
    candidates: Sequence[Candidate],
    *,
    ordered_ids: Collection[str],
    declined_ids: Collection[str],
    suggested_ids: Collection[str],
) -> list[Candidate]:
    """Step 2: available, not in the order, not declined in the session, not yet suggested."""
    excluded = set(ordered_ids) | set(declined_ids) | set(suggested_ids)
    return [
        c for c in candidates if c.product.is_available and c.product.product_id not in excluded
    ]


def rank_candidates(candidates: Sequence[Candidate]) -> list[Candidate]:
    """Step 3: manager priority first, then promoted before others, then product id."""
    return sorted(
        candidates,
        key=lambda c: (
            c.priority is None,
            c.priority if c.priority is not None else 0,
            c.product.promotion is None,
            c.product.product_id,
        ),
    )


def select_suggestions(
    ordered: Sequence[MenuProduct],
    pool: Sequence[MenuProduct],
    *,
    declined_ids: Collection[str] = (),
    suggested_ids: Collection[str] = (),
) -> list[Candidate]:
    """Steps 1 to 4: at most one suggestion per reply and two per order (shown so far counts)."""
    room = min(MAX_PER_REPLY, MAX_PER_ORDER - len(set(suggested_ids)))
    if room <= 0:
        return []
    filtered = filter_candidates(
        generate_candidates(ordered, pool),
        ordered_ids={p.product_id for p in ordered},
        declined_ids=declined_ids,
        suggested_ids=suggested_ids,
    )
    return rank_candidates(filtered)[:room]


def suggestion_sentence(candidate: Candidate) -> str:
    """Fixed Persian template naming the product and, for a promotion, the discount."""
    name = candidate.product.name
    promotion = candidate.product.promotion
    if candidate.type is SuggestionType.PROMOTION and promotion is not None:
        percent = persian_number(promotion.discount_percent)
        return f"{name} امروز {percent}٪ تخفیف داره، اضافه‌ش کنم؟"
    return f"{name} با سفارشت عالیه، اضافه‌ش کنم؟"


def accepted_reply(name: str, total: int) -> str:
    return f"{name} به سفارشت اضافه شد. جمع کل جدید: {persian_number(total)} تومان."


DECLINED_REPLY = "باشه، پیشنهادی نمی‌کنم. سفارشت همونطور که هست ثبت شده."
SUGGESTION_NOT_VALID_REPLY = "این پیشنهاد دیگه معتبر نیست."

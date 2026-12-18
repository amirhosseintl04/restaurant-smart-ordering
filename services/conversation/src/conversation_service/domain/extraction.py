"""Extraction result and its validation rules (SAD 9.2, 9.3; ADR-07). Pure Python, no I/O.

The extractor (rule-based or LLM) only reads the customer's words. It may name products only
among the retrieved candidate IDs and never states a price or availability. Validation runs
after every extraction, whichever extractor produced it.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

MIN_QTY = 1
MAX_QTY = 20
MIN_CONFIDENCE = 0.7


class Intent(StrEnum):
    """The intent set of SAD 9.2."""

    ADD_ITEMS = "add_items"
    REMOVE_ITEM = "remove_item"
    CHANGE_QUANTITY = "change_quantity"
    ASK_INFO = "ask_info"
    ORDER_STATUS = "order_status"
    CANCEL_ORDER = "cancel_order"
    OUT_OF_SCOPE = "out_of_scope"


@dataclass(frozen=True, slots=True)
class ExtractedItem:
    product_id: str
    mention: str
    qty: int = 1


@dataclass(frozen=True, slots=True)
class Extraction:
    intent: Intent
    items: tuple[ExtractedItem, ...] = ()
    unresolved_mentions: tuple[str, ...] = field(default_factory=tuple)
    confidence: float = 1.0
    # Phrases the fallback extractor could not match while the rest was understood: the order
    # is still placed and the reply tells the customer which part was missed.
    unmatched_mentions: tuple[str, ...] = field(default_factory=tuple)

    @property
    def needs_clarification(self) -> bool:
        """SAD 9.3: an order is placed only from a complete, confident extraction."""
        if self.intent is not Intent.ADD_ITEMS:
            return False
        return bool(self.unresolved_mentions) or self.confidence < MIN_CONFIDENCE or not self.items


def validate_extraction(raw: Mapping[str, Any], candidate_ids: Collection[str]) -> Extraction:
    """Turn the model's JSON into an `Extraction`, enforcing the SAD 9.3 rules.

    An item whose product is not a candidate, or whose quantity is outside 1 to 20, is dropped
    and its mention becomes unresolved, so the customer is asked instead of getting a guess.
    Raises `ValueError` or `KeyError` when the shape is unusable (the caller treats it as an
    LLM failure).
    """
    intent = Intent(raw["intent"])
    confidence = float(raw["confidence"])
    unresolved = [str(m) for m in raw.get("unresolved_mentions", [])]
    allowed = set(candidate_ids)
    items: list[ExtractedItem] = []
    for entry in raw.get("items", []):
        product_id, mention = str(entry["product_id"]), str(entry.get("mention", ""))
        qty = entry["qty"]
        if (
            product_id not in allowed
            or isinstance(qty, bool)
            or not isinstance(qty, int)
            or not MIN_QTY <= qty <= MAX_QTY
        ):
            unresolved.append(mention or product_id)
            continue
        items.append(ExtractedItem(product_id=product_id, mention=mention, qty=qty))
    return Extraction(
        intent=intent,
        items=tuple(items),
        unresolved_mentions=tuple(unresolved),
        confidence=confidence,
    )

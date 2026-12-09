"""Menu read model rules (SAD 8.3, 9.1; ADR-08, ADR-16, ADR-17). Pure Python, no I/O.

A projected item is built from three independent fact groups, each with its own `occurred_at`:

- item facts (`MenuItemUpdated`: name, aliases, description, category, price, complements),
- availability (`MenuItemAvailabilityChanged`, the only source, ADR-16),
- promotion (`PromotionActivated` / `PromotionExpired`).

Consumers must not depend on delivery order (ADR-17): a fact is applied only when its
`occurred_at` is not older than the one stored for its group, so a late old event never
overwrites a newer fact. Every `with_*` function returns the same object when the event is
ignored and a new one otherwise; callers compare with `is`.

Rules for rows built from partial facts:

- Availability is unknown (`availability_at is None`) until an availability event or a snapshot
  says otherwise, and unknown counts as unavailable (ADR-16).
- An availability or promotion event for a product that is not projected yet creates a row with
  only that fact. Its item fields stay empty (`item_at is None`), and `is_retrievable` is false,
  so retrieval and suggestions skip it until a `MenuItemUpdated` or a snapshot fills it in.
"""

import hashlib
from dataclasses import dataclass, replace
from datetime import datetime

from conversation_service.domain.normalization import normalize_chars


@dataclass(frozen=True, slots=True)
class ActivePromotion:
    promotion_id: str
    discount: int
    valid_until: datetime


@dataclass(frozen=True, slots=True)
class Complement:
    product_id: str
    priority: int


@dataclass(frozen=True, slots=True)
class ItemFacts:
    """The descriptive state carried by `MenuItemUpdated` and by a snapshot item."""

    name: str
    aliases: tuple[str, ...]
    description: str
    category: str
    price: int
    complements: tuple[Complement, ...]


@dataclass(frozen=True, slots=True)
class ProjectedItem:
    tenant_id: str
    product_id: str
    name: str = ""
    aliases: tuple[str, ...] = ()
    description: str = ""
    category: str = ""
    display_price: int | None = None
    is_available: bool = False
    active_promotion: ActivePromotion | None = None
    complements: tuple[Complement, ...] = ()
    search_text: str = ""
    embedding_source_hash: str | None = None
    item_at: datetime | None = None
    availability_at: datetime | None = None
    promotion_at: datetime | None = None

    @property
    def is_retrievable(self) -> bool:
        """True once item facts arrived; availability is checked separately by the caller."""
        return self.item_at is not None


def build_search_text(name: str, aliases: tuple[str, ...], description: str) -> str:
    """Normalized text that retrieval searches and the embedding is computed from (SAD 9.1).

    Number words stay as written (`normalize_chars` only): a menu name such as "دو نفره"
    must keep its words.
    """
    parts = [name, *aliases, description]
    return " | ".join(normalized for part in parts if (normalized := normalize_chars(part)))


def source_hash(search_text: str) -> str:
    return hashlib.sha256(search_text.encode("utf-8")).hexdigest()


def needs_embedding(item: ProjectedItem) -> bool:
    """True when the item has text and its stored embedding was made from different text."""
    return (
        item.is_retrievable
        and bool(item.search_text)
        and item.embedding_source_hash != source_hash(item.search_text)
    )


def _stale(stored: datetime | None, at: datetime) -> bool:
    return stored is not None and at < stored


def with_item_facts(item: ProjectedItem, facts: ItemFacts, at: datetime) -> ProjectedItem:
    if _stale(item.item_at, at):
        return item
    return replace(
        item,
        name=facts.name,
        aliases=facts.aliases,
        description=facts.description,
        category=facts.category,
        display_price=facts.price,
        complements=facts.complements,
        search_text=build_search_text(facts.name, facts.aliases, facts.description),
        item_at=at,
    )


def with_availability(item: ProjectedItem, is_available: bool, at: datetime) -> ProjectedItem:
    if _stale(item.availability_at, at):
        return item
    return replace(item, is_available=is_available, availability_at=at)


def with_promotion(
    item: ProjectedItem, promotion: ActivePromotion | None, at: datetime
) -> ProjectedItem:
    """Set (or, with None, clear) the promotion; used by activation and by snapshots."""
    if _stale(item.promotion_at, at):
        return item
    return replace(item, active_promotion=promotion, promotion_at=at)


def with_promotion_expired(item: ProjectedItem, promotion_id: str, at: datetime) -> ProjectedItem:
    """Clear the promotion only if it is the one that expired.

    When no promotion is active the expiry is still recorded, so an activation of the same
    promotion that arrives later but happened earlier is ignored.
    """
    current = item.active_promotion
    if current is not None and current.promotion_id != promotion_id:
        return item
    return with_promotion(item, None, at)

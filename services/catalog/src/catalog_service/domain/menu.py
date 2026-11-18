"""Menu entities and the price-quote rule (SAD 4.2, 6.4, 9.4).

Pure Python: no framework, database or clock access. "Now" is always passed in.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from catalog_service.domain.pricing import unit_price, validate_discount


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True)
class Promotion:
    """A percentage discount on one product, active in `[valid_from, valid_until)`."""

    promotion_id: str
    discount: int
    valid_until: datetime
    valid_from: datetime | None = None

    def __post_init__(self) -> None:
        validate_discount(self.discount)
        _require_aware(self.valid_until, "valid_until")
        if self.valid_from is not None:
            _require_aware(self.valid_from, "valid_from")
            if self.valid_from >= self.valid_until:
                raise ValueError("valid_from must be before valid_until")

    def is_active(self, now: datetime) -> bool:
        _require_aware(now, "now")
        started = self.valid_from is None or self.valid_from <= now
        return started and now < self.valid_until


def active_promotion(promotions: Iterable[Promotion], now: datetime) -> Promotion | None:
    """The promotion that applies now: the highest discount wins, ties by `promotion_id`.

    Overlapping promotions on one product are not expected in v1; the rule only makes the
    choice deterministic (and the most favourable to the customer) if they happen.
    """
    active = [promotion for promotion in promotions if promotion.is_active(now)]
    if not active:
        return None
    return min(active, key=lambda promotion: (-promotion.discount, promotion.promotion_id))


@dataclass(frozen=True)
class Complement:
    product_id: str
    priority: int

    def __post_init__(self) -> None:
        if self.priority < 1:
            raise ValueError("complement priority must be >= 1")


@dataclass(frozen=True)
class MenuItem:
    product_id: str
    name: str
    category: str
    price: int
    is_available: bool
    description: str = ""
    aliases: tuple[str, ...] = ()
    promotions: tuple[Promotion, ...] = ()
    complements: tuple[Complement, ...] = ()

    def __post_init__(self) -> None:
        if self.price < 0:
            raise ValueError("price must not be negative")

    def active_promotion(self, now: datetime) -> Promotion | None:
        return active_promotion(self.promotions, now)

    def sorted_complements(self) -> tuple[Complement, ...]:
        return tuple(sorted(self.complements, key=lambda c: (c.priority, c.product_id)))


@dataclass(frozen=True)
class QuoteLine:
    product_id: str
    name: str
    is_available: bool
    list_price: int
    unit_price: int
    promotion: Promotion | None


@dataclass(frozen=True)
class PriceQuote:
    items: tuple[QuoteLine, ...]
    unknown_items: tuple[str, ...] = field(default=())


def quote_line(item: MenuItem, now: datetime) -> QuoteLine:
    promotion = item.active_promotion(now)
    return QuoteLine(
        product_id=item.product_id,
        name=item.name,
        is_available=item.is_available,
        list_price=item.price,
        unit_price=unit_price(item.price, promotion.discount if promotion else None),
        promotion=promotion,
    )


def build_quote(
    requested: Sequence[str], menu: Mapping[str, MenuItem], now: datetime
) -> PriceQuote:
    """Quote every requested product once, in order of first appearance.

    Products on the menu are quoted whether available or not (availability is data that Order
    acts on, ADR-16); products not on the menu go to `unknown_items`.
    """
    lines: list[QuoteLine] = []
    unknown: list[str] = []
    seen: set[str] = set()
    for product_id in requested:
        if product_id in seen:
            continue
        seen.add(product_id)
        item = menu.get(product_id)
        if item is None:
            unknown.append(product_id)
        else:
            lines.append(quote_line(item, now))
    return PriceQuote(items=tuple(lines), unknown_items=tuple(unknown))

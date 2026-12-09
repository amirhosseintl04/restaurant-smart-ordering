"""Order lines, pricing from a Catalog quote and item edits (SAD 6.4, 10.1, 10.2; ADR-16).

Pure rules, no I/O. Prices are never taken from a request: a new line gets the unit price and
name Catalog quoted (QA-SEC2), and an existing line keeps its snapshotted unit price for its
whole life. An edit asks Catalog only about what grows: a product new to the order is quoted
for price and availability, a quantity increase on an existing line for availability only;
decreases and removals need no quote. The `OrderUpdated` deltas therefore add up exactly to
the change in the total.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from order_service.domain.status import OrderStatus

# Domain errors ----------------------------------------------------------------------------


class OrderRuleError(Exception):
    """An order rule was violated; the API maps each subclass to a problem type."""


class DuplicateProductError(OrderRuleError):
    def __init__(self, positions: Sequence[int]) -> None:
        super().__init__("each product_id may appear once in items")
        self.positions = list(positions)


class UnknownItemsError(OrderRuleError):
    def __init__(self, product_ids: Iterable[str]) -> None:
        self.product_ids = sorted(set(product_ids))
        super().__init__(f"not on the menu: {', '.join(self.product_ids)}")


class UnavailableItemsError(OrderRuleError):
    def __init__(self, product_ids: Iterable[str]) -> None:
        self.product_ids = sorted(set(product_ids))
        super().__init__(f"not available right now: {', '.join(self.product_ids)}")


class ItemsNotInOrderError(OrderRuleError):
    def __init__(self, product_ids: Iterable[str]) -> None:
        self.product_ids = sorted(set(product_ids))
        super().__init__(f"not in the order: {', '.join(self.product_ids)}")


class EmptyOrderError(OrderRuleError):
    def __init__(self) -> None:
        super().__init__("the changes would leave no item; cancel the order instead")


# Values -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class OrderLine:
    """One product of an order with its snapshotted name and unit price (`order_items`)."""

    product_id: str
    name: str
    qty: int
    unit_price: int

    @property
    def subtotal(self) -> int:
        return self.qty * self.unit_price


@dataclass(frozen=True)
class RequestedItem:
    product_id: str
    qty: int


@dataclass(frozen=True)
class QuotedProduct:
    """One line of a Catalog price quote (`QuotedItem` in `catalog.yaml`)."""

    product_id: str
    name: str
    is_available: bool
    unit_price: int


@dataclass(frozen=True)
class Quote:
    """A Catalog price quote: the quoted products and the ones not on the tenant's menu."""

    products: Mapping[str, QuotedProduct]
    unknown: frozenset[str] = frozenset()


def order_total(lines: Iterable[OrderLine]) -> int:
    return sum(line.subtotal for line in lines)


@dataclass(frozen=True)
class Order:
    """An order as stored: status of SAD 10.5 and its snapshotted lines."""

    order_id: str
    status: OrderStatus
    lines: tuple[OrderLine, ...]
    customer_ref: str
    customer_id: str | None
    created_at: datetime
    updated_at: datetime
    version: int = 1

    @property
    def total(self) -> int:
        return order_total(self.lines)


def duplicate_positions(product_ids: Sequence[str]) -> list[int]:
    """Positions of the second and later occurrences of a product id."""
    seen: set[str] = set()
    duplicates = []
    for position, product_id in enumerate(product_ids):
        if product_id in seen:
            duplicates.append(position)
        seen.add(product_id)
    return duplicates


def ensure_unique_products(items: Sequence[RequestedItem]) -> None:
    positions = duplicate_positions([item.product_id for item in items])
    if positions:
        raise DuplicateProductError(positions)


def _check_quote(quote: Quote, product_ids: Iterable[str]) -> dict[str, QuotedProduct]:
    """The quoted products, or unknown-item before item-unavailable."""
    wanted = list(product_ids)
    unknown = [pid for pid in wanted if pid in quote.unknown or pid not in quote.products]
    if unknown:
        raise UnknownItemsError(unknown)
    unavailable = [pid for pid in wanted if not quote.products[pid].is_available]
    if unavailable:
        raise UnavailableItemsError(unavailable)
    return {pid: quote.products[pid] for pid in wanted}


def price_new_order(items: Sequence[RequestedItem], quote: Quote) -> list[OrderLine]:
    """Lines of a new order, priced and named from the quote (SAD 10.1 step 10, QA-SEC2)."""
    ensure_unique_products(items)
    quoted = _check_quote(quote, (item.product_id for item in items))
    return [
        OrderLine(
            product_id=item.product_id,
            name=quoted[item.product_id].name,
            qty=item.qty,
            unit_price=quoted[item.product_id].unit_price,
        )
        for item in items
    ]


# Item edits -------------------------------------------------------------------------------


class ChangeOp(StrEnum):
    ADD = "add"
    REMOVE = "remove"
    SET_QUANTITY = "set_quantity"


@dataclass(frozen=True)
class ItemChange:
    op: ChangeOp
    product_id: str
    qty: int | None = None


@dataclass(frozen=True)
class EditPlan:
    """The quantities after all changes and what Catalog must be asked about.

    `quantities` keeps the order of the lines: existing products first, in their order, then
    new products in the order they were first added.
    """

    quantities: dict[str, int]
    new_products: tuple[str, ...]
    increased: tuple[str, ...]

    @property
    def needs_quote(self) -> bool:
        return bool(self.new_products or self.increased)

    def quote_request(self) -> list[RequestedItem]:
        """Items to quote: new products (price and availability) and increases (availability)."""
        return [
            RequestedItem(pid, self.quantities[pid])
            for pid in (*self.new_products, *self.increased)
        ]


def plan_edit(lines: Sequence[OrderLine], changes: Sequence[ItemChange]) -> EditPlan:
    """Apply `changes` in order to the current quantities (SAD 10.2, `order.yaml`).

    `add` merges into an existing line, `remove` drops the whole line, `set_quantity` sets the
    quantity of an existing line. A `remove` or `set_quantity` of a product that is not in the
    order at that point fails with `ItemsNotInOrderError`; leaving no line fails with
    `EmptyOrderError`.
    """
    original = {line.product_id: line.qty for line in lines}
    current: dict[str, int] = dict(original)
    missing: list[str] = []
    for change in changes:
        pid = change.product_id
        if change.op is ChangeOp.ADD:
            current[pid] = current.get(pid, 0) + _positive(change.qty)
        elif pid not in current:
            missing.append(pid)
        elif change.op is ChangeOp.REMOVE:
            del current[pid]
        else:
            current[pid] = _positive(change.qty)
    if missing:
        raise ItemsNotInOrderError(missing)
    if not current:
        raise EmptyOrderError

    # Existing lines keep their position; new products follow in the order they were added.
    ordered = {pid: current[pid] for pid in original if pid in current}
    ordered |= {pid: qty for pid, qty in current.items() if pid not in original}
    new_products = tuple(pid for pid in ordered if pid not in original)
    increased = tuple(pid for pid in ordered if pid in original and ordered[pid] > original[pid])
    return EditPlan(quantities=ordered, new_products=new_products, increased=increased)


def _positive(qty: int | None) -> int:
    if qty is None or qty < 1:
        raise ValueError("qty must be a positive integer")
    return qty


@dataclass(frozen=True)
class EditResult:
    """The lines after an edit and the deltas of `OrderUpdated` (ADR-16)."""

    lines: list[OrderLine]
    added: list[OrderLine] = field(default_factory=list)
    removed: list[OrderLine] = field(default_factory=list)

    @property
    def total(self) -> int:
        return order_total(self.lines)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


def apply_edit(lines: Sequence[OrderLine], plan: EditPlan, quote: Quote | None) -> EditResult:
    """The new lines: existing lines keep name and unit price, new lines take the quote's.

    Every grown product must be on the menu and available; `quote` may be None only when the
    plan needs no quote.
    """
    existing = {line.product_id: line for line in lines}
    grown = (*plan.new_products, *plan.increased)
    if grown:
        if quote is None:
            raise ValueError("this edit needs a Catalog quote")
        quoted = _check_quote(quote, grown)
    else:
        quoted = {}

    new_lines: list[OrderLine] = []
    added: list[OrderLine] = []
    for pid, qty in plan.quantities.items():
        if pid in existing:
            old = existing[pid]
            line = OrderLine(pid, old.name, qty, old.unit_price)
            if qty > old.qty:
                added.append(OrderLine(pid, old.name, qty - old.qty, old.unit_price))
        else:
            product = quoted[pid]
            line = OrderLine(pid, product.name, qty, product.unit_price)
            added.append(line)
        new_lines.append(line)

    removed = [
        OrderLine(old.product_id, old.name, old.qty - plan.quantities.get(pid, 0), old.unit_price)
        for pid, old in existing.items()
        if plan.quantities.get(pid, 0) < old.qty
    ]
    return EditResult(lines=new_lines, added=added, removed=removed)

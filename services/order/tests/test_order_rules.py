"""Order pricing and item-edit rules (SAD 6.4, 10.1, 10.2; ADR-16) and tenant state rules."""

from datetime import UTC, datetime, timedelta

import pytest

from order_service.domain.order import (
    ChangeOp,
    DuplicateProductError,
    EmptyOrderError,
    ItemChange,
    ItemsNotInOrderError,
    OrderLine,
    Quote,
    QuotedProduct,
    RequestedItem,
    UnavailableItemsError,
    UnknownItemsError,
    apply_edit,
    duplicate_positions,
    order_total,
    plan_edit,
    price_new_order,
)
from order_service.domain.tenant import TenantState, TenantStatus, accepts_orders, apply_fact

BURGER = QuotedProduct("p_12", "همبرگر مرغ", True, 185000)
SODA = QuotedProduct("p_31", "نوشابه خانواده", True, 40000)
FRIES = QuotedProduct("p_44", "سیب‌زمینی سرخ‌کرده", True, 48000)
GONE = QuotedProduct("p_50", "پیتزا", False, 300000)


def quote(*products: QuotedProduct, unknown: tuple[str, ...] = ()) -> Quote:
    return Quote({p.product_id: p for p in products}, frozenset(unknown))


def add(pid: str, qty: int) -> ItemChange:
    return ItemChange(ChangeOp.ADD, pid, qty)


def remove(pid: str) -> ItemChange:
    return ItemChange(ChangeOp.REMOVE, pid)


def set_qty(pid: str, qty: int) -> ItemChange:
    return ItemChange(ChangeOp.SET_QUANTITY, pid, qty)


LINES = [OrderLine("p_12", "همبرگر مرغ", 2, 185000), OrderLine("p_31", "نوشابه خانواده", 1, 40000)]


# New orders -------------------------------------------------------------------------------


def test_new_order_snapshots_quoted_name_and_price() -> None:
    lines = price_new_order(
        [RequestedItem("p_12", 2), RequestedItem("p_31", 1)], quote(BURGER, SODA)
    )
    assert lines == LINES
    assert order_total(lines) == 410000


def test_new_order_rejects_duplicates() -> None:
    with pytest.raises(DuplicateProductError) as info:
        price_new_order(
            [RequestedItem("p_12", 1), RequestedItem("p_31", 1), RequestedItem("p_12", 2)],
            quote(BURGER, SODA),
        )
    assert info.value.positions == [2]
    assert duplicate_positions(["a", "b", "a", "a"]) == [2, 3]


def test_unknown_item_listed_in_quote_or_missing() -> None:
    with pytest.raises(UnknownItemsError) as info:
        price_new_order(
            [RequestedItem("p_999", 1), RequestedItem("p_12", 1), RequestedItem("p_7", 1)],
            quote(BURGER, unknown=("p_999",)),
        )
    assert info.value.product_ids == ["p_7", "p_999"]


def test_unknown_wins_over_unavailable() -> None:
    with pytest.raises(UnknownItemsError):
        price_new_order(
            [RequestedItem("p_50", 1), RequestedItem("p_999", 1)],
            quote(GONE, unknown=("p_999",)),
        )


def test_unavailable_item() -> None:
    with pytest.raises(UnavailableItemsError) as info:
        price_new_order([RequestedItem("p_50", 1), RequestedItem("p_12", 1)], quote(GONE, BURGER))
    assert info.value.product_ids == ["p_50"]


# Edits ------------------------------------------------------------------------------------


def test_add_new_product_is_quoted_and_priced() -> None:
    plan = plan_edit(LINES, [add("p_44", 1)])
    assert plan.new_products == ("p_44",) and plan.increased == ()
    assert plan.quote_request() == [RequestedItem("p_44", 1)]
    result = apply_edit(LINES, plan, quote(FRIES))
    assert result.lines == [*LINES, OrderLine("p_44", FRIES.name, 1, 48000)]
    assert result.added == [OrderLine("p_44", FRIES.name, 1, 48000)]
    assert result.removed == []
    assert result.total == 458000


def test_increase_keeps_snapshot_price_even_if_catalog_changed() -> None:
    plan = plan_edit(LINES, [add("p_12", 1)])
    assert plan.increased == ("p_12",) and plan.new_products == ()
    cheaper = QuotedProduct("p_12", "نام جدید", True, 1)
    result = apply_edit(LINES, plan, quote(cheaper))
    assert result.lines[0] == OrderLine("p_12", "همبرگر مرغ", 3, 185000)
    assert result.added == [OrderLine("p_12", "همبرگر مرغ", 1, 185000)]


def test_increase_of_unavailable_line_is_rejected() -> None:
    plan = plan_edit(LINES, [set_qty("p_12", 4)])
    with pytest.raises(UnavailableItemsError):
        apply_edit(LINES, plan, quote(QuotedProduct("p_12", "x", False, 185000)))


def test_increase_of_line_removed_from_menu_is_unknown() -> None:
    plan = plan_edit(LINES, [add("p_31", 1)])
    with pytest.raises(UnknownItemsError):
        apply_edit(LINES, plan, quote(unknown=("p_31",)))


def test_decrease_and_remove_need_no_quote() -> None:
    plan = plan_edit(LINES, [set_qty("p_12", 1), remove("p_31")])
    assert not plan.needs_quote
    result = apply_edit(LINES, plan, None)
    assert result.lines == [OrderLine("p_12", "همبرگر مرغ", 1, 185000)]
    assert result.added == []
    assert result.removed == [
        OrderLine("p_12", "همبرگر مرغ", 1, 185000),
        OrderLine("p_31", "نوشابه خانواده", 1, 40000),
    ]


def test_deltas_add_up_to_total_change() -> None:
    changes = [add("p_44", 2), set_qty("p_12", 1), add("p_31", 2)]
    plan = plan_edit(LINES, changes)
    result = apply_edit(LINES, plan, quote(FRIES, SODA))
    delta = sum(line.subtotal for line in result.added) - sum(
        line.subtotal for line in result.removed
    )
    assert result.total - order_total(LINES) == delta


def test_changes_apply_in_order() -> None:
    plan = plan_edit(LINES, [add("p_44", 1), set_qty("p_44", 3), remove("p_31"), add("p_31", 2)])
    assert plan.quantities == {"p_12": 2, "p_31": 2, "p_44": 3}
    # p_31 existed, so the net increase keeps its price and only needs availability.
    assert plan.increased == ("p_31",) and plan.new_products == ("p_44",)


def test_same_quantities_are_no_change() -> None:
    result = apply_edit(LINES, plan_edit(LINES, [set_qty("p_12", 2)]), None)
    assert not result.changed and result.lines == LINES


def test_missing_items_are_collected() -> None:
    with pytest.raises(ItemsNotInOrderError) as info:
        plan_edit(LINES, [remove("p_9"), set_qty("p_8", 1), remove("p_12")])
    assert info.value.product_ids == ["p_8", "p_9"]


def test_removed_then_set_is_missing() -> None:
    with pytest.raises(ItemsNotInOrderError):
        plan_edit(LINES, [remove("p_12"), set_qty("p_12", 1)])


def test_empty_order_is_rejected() -> None:
    with pytest.raises(EmptyOrderError):
        plan_edit(LINES, [remove("p_12"), remove("p_31")])


def test_missing_wins_over_empty() -> None:
    with pytest.raises(ItemsNotInOrderError):
        plan_edit(LINES, [remove("p_12"), remove("p_31"), remove("p_9")])


def test_invalid_quantity_is_a_programming_error() -> None:
    with pytest.raises(ValueError):
        plan_edit(LINES, [ItemChange(ChangeOp.ADD, "p_44", None)])
    with pytest.raises(ValueError):
        plan_edit(LINES, [set_qty("p_12", 0)])


def test_grown_edit_without_quote_is_a_programming_error() -> None:
    with pytest.raises(ValueError):
        apply_edit(LINES, plan_edit(LINES, [add("p_44", 1)]), None)


# Tenant state -----------------------------------------------------------------------------

T0 = datetime(2026, 11, 18, 10, tzinfo=UTC)


def test_unknown_tenant_accepts_orders() -> None:
    assert accepts_orders(None)
    assert accepts_orders(TenantState(TenantStatus.ACTIVE, T0))
    assert not accepts_orders(TenantState(TenantStatus.SUSPENDED, T0, "unpaid"))


def test_newer_fact_wins_older_is_ignored() -> None:
    suspended = TenantState(TenantStatus.SUSPENDED, T0, "unpaid")
    older = TenantState(TenantStatus.ACTIVE, T0 - timedelta(seconds=1))
    newer = TenantState(TenantStatus.ACTIVE, T0 + timedelta(seconds=1))
    assert apply_fact(None, suspended) == suspended
    assert apply_fact(suspended, older) is None
    assert apply_fact(suspended, newer) == newer

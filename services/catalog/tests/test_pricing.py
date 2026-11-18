"""Domain rules: pricing, rounding, promotion selection and the quote (SAD 6.4, 9.4)."""

from datetime import UTC, datetime, timedelta

import pytest

from catalog_service.domain.menu import (
    Complement,
    MenuItem,
    Promotion,
    active_promotion,
    build_quote,
)
from catalog_service.domain.pricing import discount_amount, unit_price

NOW = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)


def promo(pid: str = "promo_1", discount: int = 20, **kwargs) -> Promotion:
    kwargs.setdefault("valid_until", NOW + timedelta(hours=1))
    return Promotion(promotion_id=pid, discount=discount, **kwargs)


# Pricing and rounding ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("list_price", "discount", "expected"),
    [
        (60000, 20, 48000),  # contract example
        (185000, None, 185000),  # no promotion
        (185001, 20, 148001),  # discount 37000.2 rounded down to 37000
        (99, 50, 50),  # discount 49.5 rounded down to 49
        (1, 1, 1),  # discount 0.01 rounded down to 0
        (40000, 100, 0),  # full discount
        (0, 30, 0),
    ],
)
def test_unit_price(list_price: int, discount: int | None, expected: int) -> None:
    assert unit_price(list_price, discount) == expected


def test_discount_is_rounded_down_and_price_stays_integer() -> None:
    assert discount_amount(185001, 20) == 37000
    assert isinstance(unit_price(185001, 33), int)
    for price in range(0, 2000, 7):
        for discount in (1, 13, 33, 50, 99):
            charged = unit_price(price, discount)
            assert charged == price - (price * discount // 100)
            assert price * (100 - discount) / 100 <= charged <= price


@pytest.mark.parametrize("discount", [0, -5, 101])
def test_discount_out_of_range_is_rejected(discount: int) -> None:
    with pytest.raises(ValueError, match="discount"):
        unit_price(1000, discount)


def test_negative_list_price_is_rejected() -> None:
    with pytest.raises(ValueError, match="negative"):
        unit_price(-1)
    with pytest.raises(ValueError, match="negative"):
        unit_price(-1, 10)


# Promotions -------------------------------------------------------------------------------


def test_promotion_window_is_half_open() -> None:
    start, end = NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    p = promo(valid_from=start, valid_until=end)
    assert p.is_active(start)
    assert p.is_active(NOW)
    assert not p.is_active(end)
    assert not p.is_active(start - timedelta(seconds=1))


def test_promotion_without_start_is_active_until_end() -> None:
    p = promo(valid_until=NOW)
    assert p.is_active(NOW - timedelta(days=365))
    assert not p.is_active(NOW)


def test_promotion_validation() -> None:
    with pytest.raises(ValueError, match="discount"):
        promo(discount=0)
    with pytest.raises(ValueError, match="timezone"):
        promo(valid_until=datetime(2030, 1, 1))
    with pytest.raises(ValueError, match="before"):
        promo(valid_from=NOW, valid_until=NOW)
    with pytest.raises(ValueError, match="timezone"):
        promo().is_active(datetime(2026, 1, 1))


def test_highest_active_discount_wins_ties_by_id() -> None:
    expired = promo("promo_a", 90, valid_until=NOW)
    small = promo("promo_b", 10)
    big_z = promo("promo_z", 30)
    big_c = promo("promo_c", 30)
    assert active_promotion([expired, small, big_z, big_c], NOW) == big_c
    assert active_promotion([expired], NOW) is None
    assert active_promotion([], NOW) is None


def test_complements_sorted_by_priority() -> None:
    item = MenuItem(
        "p_1",
        "x",
        "c",
        10,
        True,
        complements=(Complement("p_3", 2), Complement("p_2", 1)),
    )
    assert [c.product_id for c in item.sorted_complements()] == ["p_2", "p_3"]
    with pytest.raises(ValueError):
        Complement("p_2", 0)
    with pytest.raises(ValueError):
        MenuItem("p_1", "x", "c", -1, True)


# Quote ------------------------------------------------------------------------------------


def menu() -> dict[str, MenuItem]:
    return {
        "p_12": MenuItem("p_12", "همبرگر مرغ", "برگر", 185000, True),
        "p_44": MenuItem(
            "p_44", "سیب‌زمینی سرخ‌کرده", "پیش‌غذا", 60000, True, promotions=(promo("promo_7"),)
        ),
        "p_50": MenuItem("p_50", "ناموجود", "برگر", 1000, False),
    }


def test_quote_applies_promotion_and_keeps_request_order() -> None:
    quote = build_quote(["p_44", "p_12"], menu(), NOW)
    assert [line.product_id for line in quote.items] == ["p_44", "p_12"]
    fries, burger = quote.items
    assert (fries.list_price, fries.unit_price) == (60000, 48000)
    assert fries.promotion is not None and fries.promotion.promotion_id == "promo_7"
    assert (burger.list_price, burger.unit_price, burger.promotion) == (185000, 185000, None)
    assert quote.unknown_items == ()


def test_quote_flags_unavailable_and_lists_unknown_once() -> None:
    quote = build_quote(["p_50", "p_x", "p_50", "p_x", "p_y"], menu(), NOW)
    assert [(line.product_id, line.is_available) for line in quote.items] == [("p_50", False)]
    assert quote.unknown_items == ("p_x", "p_y")


def test_expired_promotion_is_not_applied() -> None:
    later = NOW + timedelta(hours=2)
    (fries,) = build_quote(["p_44"], menu(), later).items
    assert (fries.unit_price, fries.promotion) == (60000, None)

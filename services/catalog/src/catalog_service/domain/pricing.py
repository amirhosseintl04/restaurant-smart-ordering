"""Pricing rule: the unit price to charge now (SAD 6.4, 9.4; QA-SEC2).

Catalog is the only pricing authority. Amounts are integer Toman, so the rule works on
integers only and never on floats.

Rounding: the discount amount is `list_price * discount // 100`, rounded **down** to a whole
Toman, and the unit price is `list_price - discount_amount`. A fractional Toman therefore
always stays with the restaurant (the customer price is rounded up), and a 100 % discount
gives 0. Example: 185001 at 20 % is a discount of 37000 (not 37000.2), so 148001.
"""

MIN_DISCOUNT_PERCENT = 1
MAX_DISCOUNT_PERCENT = 100


def validate_discount(discount_percent: int) -> int:
    if not MIN_DISCOUNT_PERCENT <= discount_percent <= MAX_DISCOUNT_PERCENT:
        raise ValueError(
            f"discount must be between {MIN_DISCOUNT_PERCENT} and {MAX_DISCOUNT_PERCENT} "
            f"percent, got {discount_percent}"
        )
    return discount_percent


def discount_amount(list_price: int, discount_percent: int) -> int:
    """The discount in whole Toman, rounded down."""
    if list_price < 0:
        raise ValueError(f"list price must not be negative, got {list_price}")
    return list_price * validate_discount(discount_percent) // 100


def unit_price(list_price: int, discount_percent: int | None = None) -> int:
    """List price minus the active promotion percentage, in whole Toman."""
    if list_price < 0:
        raise ValueError(f"list price must not be negative, got {list_price}")
    if discount_percent is None:
        return list_price
    return list_price - discount_amount(list_price, discount_percent)

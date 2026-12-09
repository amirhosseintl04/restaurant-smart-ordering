"""Pure rules of one chat turn in the Iteration 1 skeleton (SAD 9.1, 9.6, 11.4; ADR-16).

No LLM and no retrieval yet: a text message always becomes the same fixed order, and every
amount shown to the customer comes from Order's response (SAD 9.5, ADR-07), never from here.
Customer-facing strings are Persian (CLAUDE.md language rule).
"""

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import quote

HEADER_SAFE_CHARS = "".join(chr(c) for c in range(0x21, 0x7F) if chr(c) != "%")
# Order accepts `Idempotency-Key` of at most 255 characters (order.yaml).
IDEMPOTENCY_KEY_MAX_LENGTH = 255
HASHED_KEY_PREFIX = "sha256:"
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
PERSIAN_THOUSANDS_SEPARATOR = "٬"


@dataclass(frozen=True, slots=True)
class OrderLine:
    """A requested line: product and quantity only, never a price (SAD 6.4)."""

    product_id: str
    qty: int


@dataclass(frozen=True, slots=True)
class PlacedItem:
    product_id: str
    name: str
    qty: int
    unit_price: int


@dataclass(frozen=True, slots=True)
class PlacedOrder:
    """The order as Order returned it (SAD 9.6 `order`)."""

    order_id: str
    status: str
    items: tuple[PlacedItem, ...]
    total: int
    currency: str


class RejectionReason(StrEnum):
    """Business rejections by Order that become a 200 reply (SAD 10.3, ADR-16)."""

    ITEM_UNAVAILABLE = "item-unavailable"
    INVALID_ORDER = "invalid-order"
    RESTAURANT_SUSPENDED = "restaurant-suspended"
    ORDER_NOT_EDITABLE = "order-not-editable"


# The skeleton's fixed fake order (backlog I1-09): two chicken burgers and one family soda.
FAKE_ORDER_LINES: tuple[OrderLine, ...] = (
    OrderLine(product_id="p_12", qty=2),
    OrderLine(product_id="p_31", qty=1),
)


def customer_ref(channel: str, external_user_id: str) -> str:
    """`<channel>:<external_user_id>` (order.yaml `CustomerRef`)."""
    return f"{channel}:{external_user_id}"


def _header_safe(part: str) -> str:
    # The key travels as an HTTP header, which carries printable ASCII only. Any other
    # character (and `%` itself) is percent-encoded as UTF-8, so a typical ID such as
    # `bale-msg-55120` is unchanged and a resend always yields the same key. A lone surrogate
    # (valid in JSON) is encoded too instead of failing.
    return quote(part, safe=HEADER_SAFE_CHARS, errors="surrogatepass")


def idempotency_key(
    channel: str, external_user_id: str, message_id: str, action: str | None = None
) -> str:
    """`<channel>:<external_user_id>:<message_id>`; message IDs are unique per chat (ADR-16).

    A button action appends `:<action_id>`. When the encoded key exceeds Order's 255-character
    limit, the key is `sha256:` plus the lowercase hex SHA-256 of the full encoded string, so a
    resend still yields the same key.
    """
    key = f"{channel}:{_header_safe(external_user_id)}:{_header_safe(message_id)}"
    if action:
        key = f"{key}:{action}"
    if len(key) <= IDEMPOTENCY_KEY_MAX_LENGTH:
        return key
    return HASHED_KEY_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()


def persian_number(value: int) -> str:
    """Integer with Persian digits and the Persian thousands separator, e.g. ۴۱۰٬۰۰۰."""
    return f"{value:,}".replace(",", PERSIAN_THOUSANDS_SEPARATOR).translate(PERSIAN_DIGITS)


def _join_persian(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return "، ".join(parts[:-1]) + " و " + parts[-1]


def order_placed_reply(order: PlacedOrder) -> str:
    """Template reply stating the items and the total exactly as Order returned them."""
    items = _join_persian([f"{persian_number(item.qty)} {item.name}" for item in order.items])
    return f"سفارشت ثبت شد: {items}. جمع کل: {persian_number(order.total)} تومان."


CLARIFICATION_REPLIES: dict[RejectionReason, str] = {
    RejectionReason.ITEM_UNAVAILABLE: (
        "متأسفم، بعضی از آیتم‌های سفارشت الان موجود نیست. لطفاً یه آیتم دیگه انتخاب کن."
    ),
    RejectionReason.INVALID_ORDER: (
        "متوجه سفارشت نشدم. لطفاً اسم غذاها و تعدادشون رو دوباره بنویس."
    ),
    RejectionReason.RESTAURANT_SUSPENDED: (
        "رستوران فعلاً سفارش نمی‌گیره. لطفاً کمی بعد دوباره امتحان کن."
    ),
    RejectionReason.ORDER_NOT_EDITABLE: (
        "سفارشت دیگه قابل تغییر نیست، برای همین نمی‌تونم چیزی بهش اضافه کنم."
    ),
}


def clarification_reply(reason: RejectionReason) -> str:
    return CLARIFICATION_REPLIES[reason]


ACTION_NOT_AVAILABLE_REPLY = "این دکمه هنوز فعال نشده؛ به‌زودی می‌تونی ازش استفاده کنی."

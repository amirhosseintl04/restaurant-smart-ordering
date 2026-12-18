"""Persian reply templates of the chat pipeline (SAD 9.5, 9.6). Pure Python.

Facts (names, prices, quantities, totals, statuses) are filled in from the menu projection and
from Order's responses; nothing is computed or decided here (ADR-07).
"""

from conversation_service.domain.chat import persian_number

OUT_OF_SCOPE_REPLY = "من فقط می‌تونم تو سفارش غذا کمکت کنم. بگو چی میل داری تا از منو برات ثبت کنم."
NOT_SUPPORTED_REPLY = (
    "این کار هنوز تو این نسخه پشتیبانی نمی‌شه. اگه می‌خوای چیزی سفارش بدی، اسمش رو بنویس."
)
NO_MATCH_REPLY = "متوجه سفارشت نشدم. لطفاً اسم غذاها و تعدادشون رو دوباره بنویس."
NO_ORDER_YET_REPLY = "هنوز سفارشی ثبت نکردی. اسم غذایی که می‌خوای رو بنویس."

ORDER_STATUS_TEXT: dict[str, str] = {
    "CREATED": "ثبت شده و منتظر تأیید رستوران است",
    "ACCEPTED": "توسط رستوران تأیید شده",
    "PREPARING": "در حال آماده‌سازی است",
    "READY": "آماده تحویل است",
    "DELIVERED": "تحویل داده شده",
    "CANCELLED": "لغو شده",
}


def unclear_items_reply(mentions: tuple[str, ...]) -> str:
    """Ask again; names the words that could not be matched to the menu."""
    if not mentions:
        return NO_MATCH_REPLY
    quoted = "، ".join(f"«{m}»" for m in mentions)
    return f"درباره‌ی {quoted} مطمئن نشدم. دقیق‌تر بگو کدوم آیتم منو رو می‌خوای و چند تا."


def unmatched_part_sentence(phrases: tuple[str, ...]) -> str:
    """One short sentence after the order confirmation naming what was not understood."""
    quoted = "، ".join(f"«{p}»" for p in phrases)
    return f"{quoted} رو متوجه نشدم، لطفاً دوباره بگو."


def item_unavailable_reply(name: str) -> str:
    return f"متأسفم، {name} امروز موجود نیست. لطفاً یه آیتم دیگه انتخاب کن."


def price_reply(name: str, price: int) -> str:
    return f"{name} طبق منو {persian_number(price)} تومان است."


def no_price_reply(name: str) -> str:
    return f"قیمت {name} رو الان ندارم. لطفاً از رستوران بپرس."


def no_info_reply(name: str) -> str:
    return f"درباره‌ی {name} اطلاعات بیشتری ندارم. می‌تونی از رستوران بپرسی."


def order_status_reply(order_id: str, status: str) -> str:
    text = ORDER_STATUS_TEXT.get(status, status)
    return f"سفارش {order_id} {text}."

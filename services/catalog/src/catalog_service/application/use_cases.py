"""Use cases of the internal Catalog API (SAD 11.3) and the port they read the menu through.

Both use cases are read-only: they store nothing and publish nothing (catalog.yaml).
"""

import base64
import binascii
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from catalog_service.domain.menu import MenuItem, PriceQuote, build_quote

Clock = Callable[[], datetime]


class MenuReader(Protocol):
    """Read access to one tenant's menu; every method filters by `tenant_id` (SAD 8.2)."""

    async def items_by_ids(self, tenant_id: str, product_ids: Sequence[str]) -> list[MenuItem]:
        """The tenant's items among `product_ids`, in any order; unknown IDs are skipped."""
        ...

    async def items_page(self, tenant_id: str, after: str | None, limit: int) -> list[MenuItem]:
        """Up to `limit` of the tenant's items with `product_id > after`, by `product_id`."""
        ...


class InvalidCursorError(ValueError):
    """The snapshot cursor was not produced by this service."""


def encode_cursor(last_product_id: str) -> str:
    raw = json.dumps({"after": last_product_id}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
        after = payload["after"]
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise InvalidCursorError("cursor is not valid") from exc
    if not isinstance(after, str) or not after:
        raise InvalidCursorError("cursor is not valid")
    return after


async def quote_prices(
    reader: MenuReader, tenant_id: str, product_ids: Sequence[str], now: datetime
) -> PriceQuote:
    """Price, availability and active promotion of the requested products (SAD 10.1 step 10)."""
    wanted = list(dict.fromkeys(product_ids))
    items = await reader.items_by_ids(tenant_id, wanted)
    return build_quote(product_ids, {item.product_id: item for item in items}, now)


@dataclass(frozen=True)
class SnapshotPage:
    generated_at: datetime
    items: tuple[MenuItem, ...]
    next_cursor: str | None


async def snapshot_page(
    reader: MenuReader, tenant_id: str, cursor: str | None, limit: int, now: datetime
) -> SnapshotPage:
    """One page of the tenant's menu ordered by `product_id` (SAD 8.3)."""
    if limit < 1:
        raise ValueError("limit must be >= 1")
    after = decode_cursor(cursor) if cursor is not None else None
    rows = await reader.items_page(tenant_id, after, limit + 1)
    page = tuple(rows[:limit])
    next_cursor = encode_cursor(page[-1].product_id) if len(rows) > limit else None
    return SnapshotPage(generated_at=now, items=page, next_cursor=next_cursor)

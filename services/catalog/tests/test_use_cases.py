"""Use cases with an in-memory `MenuReader` (no database)."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from catalog_service.application.use_cases import (
    InvalidCursorError,
    decode_cursor,
    encode_cursor,
    quote_prices,
    snapshot_page,
)
from catalog_service.domain.menu import MenuItem

NOW = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)


class FakeReader:
    def __init__(self, menus: dict[str, list[MenuItem]]) -> None:
        self.menus = menus
        self.requested: list[list[str]] = []

    async def items_by_ids(self, tenant_id: str, product_ids: Sequence[str]) -> list[MenuItem]:
        self.requested.append(list(product_ids))
        return [i for i in self.menus.get(tenant_id, []) if i.product_id in product_ids]

    async def items_page(self, tenant_id: str, after: str | None, limit: int) -> list[MenuItem]:
        items = sorted(self.menus.get(tenant_id, []), key=lambda i: i.product_id)
        return [i for i in items if after is None or i.product_id > after][:limit]


def item(pid: str, price: int = 1000) -> MenuItem:
    return MenuItem(pid, f"name {pid}", "c", price, True)


def test_quote_reads_each_product_once_and_only_the_tenant() -> None:
    reader = FakeReader({"t1": [item("p_1")], "t2": [item("p_2")]})
    quote = asyncio.run(quote_prices(reader, "t1", ["p_1", "p_2", "p_1"], NOW))
    assert reader.requested == [["p_1", "p_2"]]
    assert [line.product_id for line in quote.items] == ["p_1"]
    assert quote.unknown_items == ("p_2",)


def test_snapshot_pages_through_the_menu() -> None:
    reader = FakeReader({"t1": [item(f"p_{n}") for n in (3, 1, 2)]})
    first = asyncio.run(snapshot_page(reader, "t1", None, 2, NOW))
    assert [i.product_id for i in first.items] == ["p_1", "p_2"]
    assert first.next_cursor is not None and first.generated_at == NOW
    second = asyncio.run(snapshot_page(reader, "t1", first.next_cursor, 2, NOW))
    assert [i.product_id for i in second.items] == ["p_3"]
    assert second.next_cursor is None


def test_snapshot_exact_page_has_no_next_cursor() -> None:
    reader = FakeReader({"t1": [item("p_1"), item("p_2")]})
    page = asyncio.run(snapshot_page(reader, "t1", None, 2, NOW))
    assert page.next_cursor is None
    with pytest.raises(ValueError):
        asyncio.run(snapshot_page(reader, "t1", None, 0, NOW))


def test_cursor_round_trip_and_rejection() -> None:
    assert decode_cursor(encode_cursor("p_12")) == "p_12"
    after_not_string = "eyJhZnRlciI6MX0"  # {"after":1}
    for bad in ("!!!", "bm90IGpzb24", after_not_string, "e30", encode_cursor("")):
        with pytest.raises(InvalidCursorError):
            decode_cursor(bad)

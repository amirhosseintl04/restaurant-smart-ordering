"""HTTP adapter to Catalog's `GET /internal/catalog/snapshot` (`contracts/openapi/catalog.yaml`).

Used only by the projection rebuild (SAD 8.3, 11.3, ADR-08), never on the chat path. Follows
`next_cursor` until it is null, sends `X-Tenant-Id` and `X-Correlation-Id` (SAD 8.2, 13.2).
A timeout, transport error, non-200 answer or malformed body raises `CatalogUnavailableError`.
"""

from collections.abc import AsyncIterator
from typing import Any

import httpx

from conversation_service.application.projection import SnapshotItem, SnapshotPage, parse_utc
from conversation_service.domain.menu_projection import ActivePromotion, Complement, ItemFacts
from platform_lib.context import new_correlation_id
from platform_lib.http_client import internal_client, propagation_headers

CATALOG_TIMEOUT_S = 5.0
SNAPSHOT_PATH = "/internal/catalog/snapshot"
PAGE_LIMIT = 500


class CatalogUnavailableError(Exception):
    """Catalog did not return a usable snapshot page."""


def build_catalog_client(
    base_url: str, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    return internal_client(base_url, CATALOG_TIMEOUT_S, transport=transport, trust_env=False)


def _parse_item(raw: dict[str, Any]) -> SnapshotItem:
    promo = raw.get("active_promotion")
    return SnapshotItem(
        product_id=raw["product_id"],
        facts=ItemFacts(
            name=raw["name"],
            aliases=tuple(raw["aliases"]),
            description=raw["description"],
            category=raw["category"],
            price=int(raw["price"]),
            complements=tuple(
                Complement(c["product_id"], int(c["priority"])) for c in raw["complements"]
            ),
        ),
        is_available=bool(raw["is_available"]),
        promotion=(
            ActivePromotion(
                promo["promotion_id"], int(promo["discount"]), parse_utc(promo["valid_until"])
            )
            if promo
            else None
        ),
    )


class HttpCatalogSnapshot:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def pages(self, tenant_id: str) -> AsyncIterator[SnapshotPage]:
        headers = propagation_headers(tenant_id=tenant_id) | (
            {}
            if propagation_headers().get("X-Correlation-Id")
            else {"X-Correlation-Id": new_correlation_id()}
        )
        cursor: str | None = None
        while True:
            params: dict[str, str | int] = {"limit": PAGE_LIMIT}
            if cursor:
                params["cursor"] = cursor
            try:
                response = await self._client.get(SNAPSHOT_PATH, params=params, headers=headers)
            except httpx.HTTPError as exc:
                raise CatalogUnavailableError(f"Catalog unreachable: {type(exc).__name__}") from exc
            if response.status_code != httpx.codes.OK:
                raise CatalogUnavailableError(f"Catalog answered {response.status_code}")
            try:
                body = response.json()
                page = SnapshotPage(
                    generated_at=parse_utc(body["generated_at"]),
                    items=tuple(_parse_item(item) for item in body["items"]),
                )
                cursor = body["next_cursor"]
            except (ValueError, KeyError, TypeError) as exc:
                raise CatalogUnavailableError("Catalog answered with an invalid body") from exc
            yield page
            if not cursor:
                return

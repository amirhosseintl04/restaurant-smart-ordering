"""Catalog price quote over HTTP (`POST /internal/catalog/price-quote`, SAD 6.1, 6.3, 6.4).

The whole call is bounded by 2 s (SAD 6.3: Order -> Catalog), not only each socket phase.
A timeout, a transport error, a non-200 answer or a body that does not match `PriceQuote`
raises `CatalogUnavailableError`, which the API answers with `503 upstream-unavailable`.
`X-Tenant-Id` and `X-Correlation-Id` are propagated (SAD 8.2, 13.2).
"""

import asyncio
from collections.abc import Sequence
from typing import Annotated

import httpx
from pydantic import BaseModel, Field, ValidationError

from order_service.application.ports import CatalogUnavailableError
from order_service.domain.order import Quote, QuotedProduct, RequestedItem
from platform_lib.http_client import propagation_headers
from platform_lib.logs import get_logger

PRICE_QUOTE_PATH = "/internal/catalog/price-quote"
CATALOG_TIMEOUT_S = 2.0

logger = get_logger(__name__)


class _QuotedItem(BaseModel):
    product_id: str
    name: Annotated[str, Field(min_length=1)]
    is_available: bool
    unit_price: Annotated[int, Field(ge=0)]


class _PriceQuote(BaseModel):
    items: list[_QuotedItem]
    unknown_items: list[str]


class HttpPriceQuoter:
    def __init__(self, client: httpx.AsyncClient, timeout_s: float = CATALOG_TIMEOUT_S) -> None:
        self._client = client
        self._timeout_s = timeout_s

    async def quote(self, tenant_id: str, items: Sequence[RequestedItem]) -> Quote:
        payload = {"items": [{"product_id": i.product_id, "qty": i.qty} for i in items]}
        try:
            async with asyncio.timeout(self._timeout_s):
                response = await self._client.post(
                    PRICE_QUOTE_PATH,
                    json=payload,
                    headers=propagation_headers(tenant_id=tenant_id),
                )
        except (TimeoutError, httpx.HTTPError) as exc:
            logger.warning("catalog_unavailable", error=type(exc).__name__)
            raise CatalogUnavailableError("Catalog did not answer in time.") from exc
        if response.status_code != 200:
            logger.warning("catalog_unexpected_status", status=response.status_code)
            raise CatalogUnavailableError(f"Catalog answered {response.status_code}.")
        try:
            body = _PriceQuote.model_validate_json(response.content)
        except ValidationError as exc:
            logger.warning("catalog_invalid_quote", errors=exc.error_count())
            raise CatalogUnavailableError("Catalog answered an invalid quote.") from exc
        return Quote(
            products={
                item.product_id: QuotedProduct(
                    item.product_id, item.name, item.is_available, item.unit_price
                )
                for item in body.items
            },
            unknown=frozenset(body.unknown_items),
        )

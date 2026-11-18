"""Internal Catalog endpoints (SAD 11.3, `contracts/openapi/catalog.yaml`).

`X-Tenant-Id` is checked by the platform middleware (400 when missing) and every read is
scoped to that tenant (SAD 8.2).
"""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from catalog_service.api.schemas import CatalogSnapshot, PriceQuoteRequest, PriceQuoteResponse
from catalog_service.api.schemas import SnapshotItem as SnapshotItemSchema
from catalog_service.application.use_cases import (
    InvalidCursorError,
    quote_prices,
    snapshot_page,
)
from catalog_service.infrastructure.repository import SqlMenuReader
from platform_lib.app import tenant_id as current_tenant_id
from platform_lib.problems import ProblemError, ProblemType

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

router = APIRouter(prefix="/internal/catalog", tags=["internal"])


def _documented_headers(
    x_tenant_id: Annotated[
        str,
        Header(
            alias="X-Tenant-Id",
            pattern=ID_PATTERN,
            description="Tenant of the request, propagated by the internal caller (SAD 8.2).",
        ),
    ],
    x_correlation_id: Annotated[
        str | None,
        Header(
            alias="X-Correlation-Id",
            min_length=1,
            max_length=128,
            description="Correlation ID; generated when absent (SAD 11.1, 13.2).",
        ),
    ] = None,
) -> None:
    """Puts the contract headers into the OpenAPI document; the middleware enforces them."""


async def _session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessions() as session:
        yield session


def _now(request: Request) -> datetime:
    return request.app.state.clock()


Tenant = Annotated[str, Depends(current_tenant_id)]
Session = Annotated[AsyncSession, Depends(_session)]
Now = Annotated[datetime, Depends(_now)]


@router.post(
    "/price-quote",
    operation_id="quote_prices",
    summary="Valid price, availability and promotion for items (Order → Catalog)",
    response_model=PriceQuoteResponse,
    dependencies=[Depends(_documented_headers)],
)
async def post_price_quote(
    body: PriceQuoteRequest, tenant: Tenant, session: Session, now: Now
) -> PriceQuoteResponse:
    quote = await quote_prices(
        SqlMenuReader(session), tenant, [item.product_id for item in body.items], now
    )
    return PriceQuoteResponse.from_domain(quote, quoted_at=now)


@router.get(
    "/snapshot",
    operation_id="get_catalog_snapshot",
    summary="Full menu of the tenant (Conversation → Catalog)",
    response_model=CatalogSnapshot,
    dependencies=[Depends(_documented_headers)],
)
async def get_snapshot(
    tenant: Tenant,
    session: Session,
    now: Now,
    cursor: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
) -> CatalogSnapshot:
    try:
        page = await snapshot_page(SqlMenuReader(session), tenant, cursor, limit, now)
    except InvalidCursorError:
        raise ProblemError(
            ProblemType.VALIDATION_ERROR,
            detail="The request is not valid.",
            errors=[{"pointer": "query.cursor", "detail": "Cursor is not valid"}],
        ) from None
    return CatalogSnapshot(
        generated_at=page.generated_at,
        items=[SnapshotItemSchema.from_domain(item, now) for item in page.items],
        next_cursor=page.next_cursor,
    )

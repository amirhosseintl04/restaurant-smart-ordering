"""Order endpoints of `contracts/openapi/order.yaml` (SAD 11.2, 11.3).

`X-Tenant-Id` is checked by the platform middleware (400 when missing) and every use case is
scoped to that tenant (SAD 8.2). Domain and use-case errors become the contract's problem
types (SAD 11.5, ADR-16). Bodies are returned as stored, so an idempotent replay answers
byte-for-byte what the first request answered.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Path, Query, Request
from fastapi.responses import JSONResponse

from order_service.api.schemas import (
    ID_PATTERN,
    CreateOrderRequest,
    Order,
    OrderList,
    UpdateOrderItemsRequest,
)
from order_service.application.ports import CatalogUnavailableError
from order_service.application.use_cases import (
    IdempotencyKeyReusedError,
    InvalidCursorError,
    OrderNotFoundError,
    OrderService,
    RestaurantSuspendedError,
)
from order_service.domain.order import (
    DuplicateProductError,
    EmptyOrderError,
    ItemsNotInOrderError,
    UnavailableItemsError,
    UnknownItemsError,
)
from order_service.domain.status import OrderNotEditableError, OrderStatus
from platform_lib.app import tenant_id as current_tenant_id
from platform_lib.problems import ProblemError, ProblemType


def _documented_headers(
    x_tenant_id: Annotated[
        str,
        Header(
            alias="X-Tenant-Id",
            pattern=ID_PATTERN,
            description="Tenant of the request (SAD 8.2).",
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


def _service(request: Request) -> OrderService:
    return request.app.state.order_service


Tenant = Annotated[str, Depends(current_tenant_id)]
Service = Annotated[OrderService, Depends(_service)]
IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        description="`<channel>:<external_user_id>:<message_id>`; unique per tenant (SAD 6.3).",
    ),
]
OrderId = Annotated[str, Path(pattern=ID_PATTERN)]

internal = APIRouter(
    prefix="/internal/orders", tags=["internal"], dependencies=[Depends(_documented_headers)]
)
public = APIRouter(
    prefix="/v1/orders", tags=["public"], dependencies=[Depends(_documented_headers)]
)


def _problem(exc: Exception) -> ProblemError:
    """The contract problem for a domain or use-case error."""
    match exc:
        case RestaurantSuspendedError():
            return ProblemError(ProblemType.RESTAURANT_SUSPENDED, detail=str(exc))
        case IdempotencyKeyReusedError():
            return ProblemError(ProblemType.IDEMPOTENCY_KEY_REUSED, detail=str(exc))
        case OrderNotFoundError():
            return ProblemError(ProblemType.NOT_FOUND, detail=str(exc))
        case CatalogUnavailableError():
            return ProblemError(ProblemType.UPSTREAM_UNAVAILABLE, detail=str(exc))
        case UnknownItemsError():
            ids = exc.product_ids
            return ProblemError(
                ProblemType.UNKNOWN_ITEM,
                detail=f"Product {', '.join(ids)} is not on the menu.",
                unknown_items=ids,
            )
        case UnavailableItemsError():
            ids = exc.product_ids
            return ProblemError(
                ProblemType.ITEM_UNAVAILABLE,
                detail=f"Product {', '.join(ids)} is not available right now.",
                unavailable_items=ids,
            )
        case ItemsNotInOrderError():
            ids = exc.product_ids
            return ProblemError(
                ProblemType.ITEM_NOT_IN_ORDER,
                detail=f"Product {', '.join(ids)} is not in the order.",
                missing_items=ids,
            )
        case EmptyOrderError():
            return ProblemError(
                ProblemType.EMPTY_ORDER,
                detail="The changes would leave no item; cancel the order instead.",
            )
        case OrderNotEditableError():
            return ProblemError(
                ProblemType.ORDER_NOT_EDITABLE,
                detail=f"Order is {exc.status}; items can be edited only in CREATED.",
                order_status=exc.status.value,
            )
        case DuplicateProductError():
            return ProblemError(
                ProblemType.VALIDATION_ERROR,
                detail="The request is not valid.",
                errors=[
                    {"pointer": f"body.items.{p}.product_id", "detail": "Duplicate product_id"}
                    for p in exc.positions
                ],
            )
    raise exc


MAPPED_ERRORS = (
    RestaurantSuspendedError,
    IdempotencyKeyReusedError,
    OrderNotFoundError,
    CatalogUnavailableError,
    UnknownItemsError,
    UnavailableItemsError,
    ItemsNotInOrderError,
    EmptyOrderError,
    OrderNotEditableError,
    DuplicateProductError,
)


def _order_response(body: dict[str, Any], status_code: int) -> JSONResponse:
    return JSONResponse(body, status_code=status_code)


@internal.post(
    "",
    operation_id="create_order",
    summary="Create an order (Conversation → Order)",
    status_code=201,
    response_model=Order,
    responses={200: {"model": Order, "description": "Idempotent replay."}},
)
async def create_order(
    body: CreateOrderRequest, tenant: Tenant, service: Service, idempotency_key: IdempotencyKey
) -> JSONResponse:
    try:
        result = await service.create_order(
            tenant,
            idempotency_key,
            customer_ref=body.customer_ref,
            customer_id=body.customer_id,
            items=body.requested(),
            body=body.model_dump(mode="json"),
        )
    except MAPPED_ERRORS as exc:
        raise _problem(exc) from None
    return _order_response(result.body, 200 if result.replayed else 201)


@internal.get(
    "/{order_id}",
    operation_id="get_order",
    summary="Read an order (Conversation → Order)",
    response_model=Order,
)
async def get_order(order_id: OrderId, tenant: Tenant, service: Service) -> JSONResponse:
    try:
        body = await service.get_order(tenant, order_id)
    except OrderNotFoundError as exc:
        raise _problem(exc) from None
    return _order_response(body, 200)


@internal.patch(
    "/{order_id}/items",
    operation_id="update_order_items",
    summary="Add, remove or change item quantities (Conversation → Order)",
    response_model=Order,
)
async def update_order_items(
    order_id: OrderId,
    body: UpdateOrderItemsRequest,
    tenant: Tenant,
    service: Service,
    idempotency_key: IdempotencyKey,
) -> JSONResponse:
    try:
        result = await service.update_items(
            tenant,
            order_id,
            idempotency_key,
            changes=body.to_domain(),
            body=body.model_dump(mode="json"),
        )
    except MAPPED_ERRORS as exc:
        raise _problem(exc) from None
    return _order_response(result.body, 200)


@public.get(
    "",
    operation_id="list_orders",
    summary="Order queue filtered by status (staff)",
    response_model=OrderList,
)
async def list_orders(
    tenant: Tenant,
    service: Service,
    status: OrderStatus | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> JSONResponse:
    try:
        page = await service.list_orders(tenant, status, cursor, limit)
    except InvalidCursorError:
        raise ProblemError(
            ProblemType.VALIDATION_ERROR,
            detail="The request is not valid.",
            errors=[{"pointer": "query.cursor", "detail": "Cursor is not valid"}],
        ) from None
    return JSONResponse({"items": page.items, "next_cursor": page.next_cursor})

"""HTTP adapter to Order's `POST /internal/orders` (`contracts/openapi/order.yaml`, SAD 6.1).

The client comes from `platform_lib.http_client.internal_client`, so `X-Correlation-Id` and
`X-Tenant-Id` are propagated (SAD 8.2, 13.2); the tenant is also set explicitly. Timeout 3 s
(SAD 6.3). Order's 409, 422 and 403 are business rejections; a timeout, a transport error, a
5xx or an unreadable success body is `OrderUnavailableError` (503 `upstream-unavailable`).
"""

from collections.abc import Sequence
from typing import Any

import httpx

from conversation_service.application.ports import OrderRejected, OrderUnavailableError
from conversation_service.domain.chat import OrderLine, PlacedItem, PlacedOrder, RejectionReason
from platform_lib.http_client import propagation_headers
from platform_lib.logs import get_logger

ORDER_TIMEOUT_S = 3.0
CREATE_ORDER_PATH = "/internal/orders"
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"

REJECTIONS: dict[int, RejectionReason] = {
    409: RejectionReason.ITEM_UNAVAILABLE,
    422: RejectionReason.INVALID_ORDER,
    403: RejectionReason.RESTAURANT_SUSPENDED,
}

logger = get_logger(__name__)


def _problem_slug(response: httpx.Response) -> str | None:
    try:
        type_uri = response.json().get("type")
    except (ValueError, AttributeError):
        return None
    return type_uri.rsplit("/", 1)[-1] if isinstance(type_uri, str) else None


def parse_order(body: Any) -> PlacedOrder:
    """The `Order` schema fields Conversation shows (SAD 9.6); raises on a malformed body."""
    items = tuple(
        PlacedItem(
            product_id=str(item["product_id"]),
            name=str(item["name"]),
            qty=int(item["qty"]),
            unit_price=int(item["unit_price"]),
        )
        for item in body["items"]
    )
    return PlacedOrder(
        order_id=str(body["order_id"]),
        status=str(body["status"]),
        items=items,
        total=int(body["total"]),
        currency=str(body["currency"]),
    )


class HttpOrderGateway:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def create_order(
        self,
        *,
        tenant_id: str,
        customer_ref: str,
        lines: Sequence[OrderLine],
        idempotency_key: str,
    ) -> PlacedOrder | OrderRejected:
        headers = propagation_headers(tenant_id=tenant_id) | {
            IDEMPOTENCY_KEY_HEADER: idempotency_key
        }
        body = {
            "customer_ref": customer_ref,
            "items": [{"product_id": line.product_id, "qty": line.qty} for line in lines],
        }
        try:
            response = await self._client.post(CREATE_ORDER_PATH, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            logger.warning("order_call_timeout", error=type(exc).__name__)
            raise OrderUnavailableError("Order did not answer in time.") from exc
        except httpx.TransportError as exc:
            logger.warning("order_call_failed", error=type(exc).__name__)
            raise OrderUnavailableError("Order is unreachable.") from exc

        status = response.status_code
        if status in (200, 201):
            try:
                order = parse_order(response.json())
            except (ValueError, KeyError, TypeError) as exc:
                logger.error("order_response_invalid", status=status)
                raise OrderUnavailableError("Order answered with an invalid body.") from exc
            logger.info("order_placed", order_id=order.order_id, replay=status == 200)
            return order
        if status in REJECTIONS:
            logger.info("order_rejected", status=status, problem=_problem_slug(response))
            return OrderRejected(reason=REJECTIONS[status])
        if status >= 500:
            logger.warning("order_call_failed", status=status, problem=_problem_slug(response))
            raise OrderUnavailableError("Order is unavailable.")
        # 400 and anything else undocumented is a bug on this side: a 500 internal-error.
        logger.error("order_call_unexpected_status", status=status, problem=_problem_slug(response))
        raise RuntimeError(f"unexpected status {status} from Order")

    async def _call(
        self,
        method: str,
        path: str,
        *,
        tenant_id: str,
        idempotency_key: str | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> PlacedOrder | OrderRejected:
        """GET or PATCH an existing order with the failure mapping of SAD 6.3."""
        headers = propagation_headers(tenant_id=tenant_id)
        if idempotency_key:
            headers[IDEMPOTENCY_KEY_HEADER] = idempotency_key
        try:
            response = await self._client.request(method, path, headers=headers, json=json_body)
        except httpx.TimeoutException as exc:
            logger.warning("order_call_timeout", error=type(exc).__name__)
            raise OrderUnavailableError("Order did not answer in time.") from exc
        except httpx.TransportError as exc:
            logger.warning("order_call_failed", error=type(exc).__name__)
            raise OrderUnavailableError("Order is unreachable.") from exc

        status = response.status_code
        slug = _problem_slug(response)
        if status == 200:
            try:
                return parse_order(response.json())
            except (ValueError, KeyError, TypeError) as exc:
                logger.error("order_response_invalid", status=status)
                raise OrderUnavailableError("Order answered with an invalid body.") from exc
        if status == 409 and slug == "order-not-editable":
            return OrderRejected(reason=RejectionReason.ORDER_NOT_EDITABLE)
        if status == 404:
            return OrderRejected(reason=RejectionReason.ORDER_NOT_EDITABLE)
        if status in REJECTIONS:
            logger.info("order_edit_rejected", status=status, problem=slug)
            return OrderRejected(reason=REJECTIONS[status])
        if status >= 500:
            logger.warning("order_call_failed", status=status, problem=slug)
            raise OrderUnavailableError("Order is unavailable.")
        logger.error("order_call_unexpected_status", status=status, problem=slug)
        raise RuntimeError(f"unexpected status {status} from Order")

    async def get_order(self, *, tenant_id: str, order_id: str) -> PlacedOrder | OrderRejected:
        return await self._call("GET", f"{CREATE_ORDER_PATH}/{order_id}", tenant_id=tenant_id)

    async def add_item(
        self, *, tenant_id: str, order_id: str, product_id: str, qty: int, idempotency_key: str
    ) -> PlacedOrder | OrderRejected:
        return await self._call(
            "PATCH",
            f"{CREATE_ORDER_PATH}/{order_id}/items",
            tenant_id=tenant_id,
            idempotency_key=idempotency_key,
            json_body={"changes": [{"op": "add", "product_id": product_id, "qty": qty}]},
        )

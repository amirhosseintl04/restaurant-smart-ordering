"""Order use cases: create, edit items, read and list (SAD 6.3, 6.4, 10.1, 10.2, 11.3).

Catalog is called outside any database transaction, so no connection is held during the 2 s
upstream call; the order, its idempotency key and its outbox row are then written in one
transaction (SAD 6.3, ADR-10). Nothing is stored when Catalog fails.

Idempotency (SAD 6.3, ADR-16): the key is unique per tenant and bound to the operation, the
order and a hash of the request body. A repeat with the same key and body replays the stored
first answer with `200` and publishes nothing; the same key with anything else is
`IdempotencyKeyReusedError`. Two concurrent first requests race on the primary key of
`idempotency_keys`: the loser rolls back and replays the winner's answer.
"""

import base64
import binascii
import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from order_service.application.ports import (
    ConcurrentWriteError,
    IdempotencyRecord,
    PriceQuoter,
    UnitOfWork,
)
from order_service.application.views import (
    order_created_data,
    order_json,
    order_updated_data,
)
from order_service.domain.order import (
    ItemChange,
    Order,
    RequestedItem,
    apply_edit,
    ensure_unique_products,
    plan_edit,
    price_new_order,
)
from order_service.domain.status import OrderStatus, ensure_editable
from order_service.domain.tenant import accepts_orders
from platform_lib.envelope import EventEnvelope

CREATE_ORDER = "create_order"
UPDATE_ORDER_ITEMS = "update_order_items"
# Optimistic-concurrency retries of an item edit that raced another edit of the same order.
MAX_EDIT_ATTEMPTS = 5

Clock = Callable[[], datetime]
IdFactory = Callable[[], str]
UnitOfWorkFactory = Callable[[], UnitOfWork]


class OrderNotFoundError(Exception):
    def __init__(self, order_id: str) -> None:
        super().__init__(f"Order {order_id} does not exist.")
        self.order_id = order_id


class IdempotencyKeyReusedError(Exception):
    def __init__(self) -> None:
        super().__init__("The Idempotency-Key was already used for a different request.")


class RestaurantSuspendedError(Exception):
    def __init__(self, tenant_id: str) -> None:
        super().__init__(f"Restaurant {tenant_id} is suspended.")
        self.tenant_id = tenant_id


class InvalidCursorError(Exception):
    pass


@dataclass(frozen=True)
class OrderResult:
    body: dict[str, Any]
    replayed: bool = False


@dataclass(frozen=True)
class OrderPage:
    items: list[dict[str, Any]]
    next_cursor: str | None


def new_order_id() -> str:
    return f"ord_{uuid.uuid4().hex}"


def request_hash(operation: str, order_id: str | None, body: dict[str, Any]) -> str:
    """Stable fingerprint of a request: operation, target order and canonical JSON body."""
    canonical = json.dumps(
        {"operation": operation, "order_id": order_id, "body": body},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def encode_cursor(order: Order) -> str:
    raw = json.dumps({"c": order.created_at.isoformat(), "o": order.order_id}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
        created_at = datetime.fromisoformat(payload["c"])
        order_id = payload["o"]
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise InvalidCursorError from exc
    if created_at.utcoffset() is None or not isinstance(order_id, str):
        raise InvalidCursorError
    return created_at, order_id


class OrderService:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        quoter: PriceQuoter,
        *,
        producer: str,
        clock: Clock,
        new_id: IdFactory = new_order_id,
    ) -> None:
        self._uow = unit_of_work
        self._quoter = quoter
        self._producer = producer
        self._clock = clock
        self._new_id = new_id

    # Create -------------------------------------------------------------------------------

    async def create_order(
        self,
        tenant_id: str,
        idempotency_key: str,
        *,
        customer_ref: str,
        customer_id: str | None,
        items: Sequence[RequestedItem],
        body: dict[str, Any],
    ) -> OrderResult:
        fingerprint = request_hash(CREATE_ORDER, None, body)
        async with self._uow() as uow:
            replay = await self._replay(uow, tenant_id, idempotency_key, fingerprint)
            if replay is not None:
                return replay
            await self._ensure_active(uow, tenant_id)

        ensure_unique_products(items)
        quote = await self._quoter.quote(tenant_id, items)
        lines = price_new_order(items, quote)

        now = self._clock()
        order = Order(
            order_id=self._new_id(),
            status=OrderStatus.CREATED,
            lines=tuple(lines),
            customer_ref=customer_ref,
            customer_id=customer_id,
            created_at=now,
            updated_at=now,
        )
        response = order_json(order)
        record = IdempotencyRecord(CREATE_ORDER, order.order_id, fingerprint, response)
        try:
            async with self._uow() as uow:
                await uow.orders.add(tenant_id, order, None)
                uow.keys.add(tenant_id, idempotency_key, record, now)
                uow.publish(self._event("OrderCreated", tenant_id, order_created_data(order)))
                await uow.commit()
        except ConcurrentWriteError:
            return await self._replay_after_race(tenant_id, idempotency_key, fingerprint)
        return OrderResult(response)

    # Edit items ---------------------------------------------------------------------------

    async def update_items(
        self,
        tenant_id: str,
        order_id: str,
        idempotency_key: str,
        *,
        changes: Sequence[ItemChange],
        body: dict[str, Any],
    ) -> OrderResult:
        fingerprint = request_hash(UPDATE_ORDER_ITEMS, order_id, body)
        for _ in range(MAX_EDIT_ATTEMPTS):
            async with self._uow() as uow:
                order = await uow.orders.get(tenant_id, order_id)
                if order is None:
                    raise OrderNotFoundError(order_id)
                replay = await self._replay(uow, tenant_id, idempotency_key, fingerprint)
                if replay is not None:
                    return replay
                await self._ensure_active(uow, tenant_id)

            ensure_editable(order.status)
            plan = plan_edit(order.lines, changes)
            quote = (
                await self._quoter.quote(tenant_id, plan.quote_request())
                if plan.needs_quote
                else None
            )
            result = apply_edit(order.lines, plan, quote)

            now = self._clock()
            edited = order
            if result.changed:
                edited = replace(
                    order, lines=tuple(result.lines), updated_at=now, version=order.version + 1
                )
            response = order_json(edited)
            record = IdempotencyRecord(UPDATE_ORDER_ITEMS, order_id, fingerprint, response)
            try:
                async with self._uow() as uow:
                    if result.changed:
                        stored = await uow.orders.replace_lines(tenant_id, order, result.lines, now)
                        if not stored:
                            continue  # changed meanwhile: leave without commit, plan again
                        data = order_updated_data(edited, result.added, result.removed)
                        uow.publish(self._event("OrderUpdated", tenant_id, data))
                    uow.keys.add(tenant_id, idempotency_key, record, now)
                    await uow.commit()
            except ConcurrentWriteError:
                return await self._replay_after_race(tenant_id, idempotency_key, fingerprint)
            return OrderResult(response)
        raise ConcurrentWriteError(f"order {order_id} kept changing during the edit")

    # Reads --------------------------------------------------------------------------------

    async def get_order(self, tenant_id: str, order_id: str) -> dict[str, Any]:
        async with self._uow() as uow:
            order = await uow.orders.get(tenant_id, order_id)
        if order is None:
            raise OrderNotFoundError(order_id)
        return order_json(order)

    async def list_orders(
        self, tenant_id: str, status: OrderStatus | None, cursor: str | None, limit: int
    ) -> OrderPage:
        after = decode_cursor(cursor) if cursor is not None else None
        async with self._uow() as uow:
            orders = await uow.orders.page(tenant_id, status, after, limit + 1)
        page, more = orders[:limit], len(orders) > limit
        return OrderPage(
            items=[order_json(order) for order in page],
            next_cursor=encode_cursor(page[-1]) if more and page else None,
        )

    # Helpers ------------------------------------------------------------------------------

    @staticmethod
    async def _replay(
        uow: UnitOfWork, tenant_id: str, key: str, fingerprint: str
    ) -> OrderResult | None:
        record = await uow.keys.get(tenant_id, key)
        if record is None:
            return None
        if record.request_hash != fingerprint:
            raise IdempotencyKeyReusedError
        return OrderResult(record.response_body, replayed=True)

    async def _replay_after_race(self, tenant_id: str, key: str, fingerprint: str) -> OrderResult:
        async with self._uow() as uow:
            replay = await self._replay(uow, tenant_id, key, fingerprint)
        if replay is None:
            raise ConcurrentWriteError("commit failed without a stored idempotency key")
        return replay

    @staticmethod
    async def _ensure_active(uow: UnitOfWork, tenant_id: str) -> None:
        if not accepts_orders(await uow.tenants.get(tenant_id)):
            raise RestaurantSuspendedError(tenant_id)

    def _event(self, event_type: str, tenant_id: str, data: dict[str, Any]) -> EventEnvelope:
        return EventEnvelope.new(
            event_type=event_type, data=data, producer=self._producer, tenant_id=tenant_id
        )

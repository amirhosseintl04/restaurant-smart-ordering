"""Menu and promotion commands that publish events (SAD 6.3, 7.1, 8.3, 9.4; ADR-10, ADR-16).

No public HTTP endpoint calls these in Iteration 2 (the contract has none); the manager
dashboard, the expiry task and the `publish_menu` command do. Every use case changes the
tables through a `MenuWriter` and stages the matching events through an `EventPublisher` that
writes to the outbox. The caller owns the transaction, so a change and its events commit or
roll back together. Availability travels only in `MenuItemAvailabilityChanged` (ADR-16 E13);
complements travel inside `MenuItemUpdated` (E12); promotions have their own events (E14).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from catalog_service.domain.menu import Complement, MenuItem
from platform_lib.envelope import EventEnvelope

PRODUCER = "catalog-service"

EventPublisher = Callable[[EventEnvelope], None]


class ItemNotFoundError(LookupError):
    """The product does not exist for the tenant."""


class PromotionNotFoundError(LookupError):
    """The promotion does not exist for the tenant."""


@dataclass(frozen=True)
class ItemDraft:
    """Full descriptive state of an item. `is_available=None` keeps the current value."""

    product_id: str
    name: str
    category_id: str
    category_name: str
    price: int
    description: str = ""
    aliases: tuple[str, ...] = ()
    complements: tuple[Complement, ...] = ()
    is_available: bool | None = None


@dataclass(frozen=True)
class SavedItem:
    item: MenuItem
    created: bool
    availability_changed: bool


@dataclass(frozen=True)
class DuePromotion:
    tenant_id: str
    promotion_id: str
    product_id: str


@dataclass(frozen=True)
class StoredPromotion:
    promotion_id: str
    product_id: str
    discount: int
    valid_until: datetime
    expired: bool = False


class MenuWriter(Protocol):
    """Write access to the tables; every method filters by `tenant_id` (SAD 8.2)."""

    async def save_item(self, tenant_id: str, draft: ItemDraft) -> SavedItem: ...

    async def set_availability(
        self, tenant_id: str, product_id: str, is_available: bool
    ) -> bool | None:
        """True when the value changed, False when it was already set, None if unknown."""
        ...

    async def item_exists(self, tenant_id: str, product_id: str) -> bool: ...

    async def save_promotion(
        self,
        tenant_id: str,
        promotion_id: str,
        product_id: str,
        discount: int,
        valid_from: datetime | None,
        valid_until: datetime,
    ) -> None: ...

    async def get_promotion(self, tenant_id: str, promotion_id: str) -> StoredPromotion | None: ...

    async def mark_expired(self, tenant_id: str, promotion_id: str, at: datetime) -> None: ...

    async def due_promotions(self, now: datetime, limit: int) -> Sequence[DuePromotion]:
        """Promotions of all tenants still marked active whose window has ended."""
        ...


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _event(
    event_type: str, tenant_id: str, data: dict, correlation_id: str | None
) -> EventEnvelope:
    return EventEnvelope.new(
        event_type=event_type,
        data=data,
        producer=PRODUCER,
        tenant_id=tenant_id,
        correlation_id=correlation_id,
    )


def menu_item_updated(
    tenant_id: str, item: MenuItem, correlation_id: str | None = None
) -> EventEnvelope:
    data = {
        "product_id": item.product_id,
        "name": item.name,
        "aliases": list(item.aliases),
        "description": item.description,
        "price": item.price,
        "category": item.category,
        "complements": [
            {"product_id": c.product_id, "priority": c.priority}
            for c in sorted(item.complements, key=lambda c: (c.priority, c.product_id))
        ],
    }
    return _event("MenuItemUpdated", tenant_id, data, correlation_id)


def menu_item_availability_changed(
    tenant_id: str, product_id: str, is_available: bool, correlation_id: str | None = None
) -> EventEnvelope:
    data = {"product_id": product_id, "is_available": is_available}
    return _event("MenuItemAvailabilityChanged", tenant_id, data, correlation_id)


def promotion_activated(
    tenant_id: str,
    promotion_id: str,
    product_id: str,
    discount: int,
    valid_until: datetime,
    correlation_id: str | None = None,
) -> EventEnvelope:
    data = {
        "promotion_id": promotion_id,
        "product_id": product_id,
        "discount": discount,
        "valid_until": _iso_utc(valid_until),
    }
    return _event("PromotionActivated", tenant_id, data, correlation_id)


def promotion_expired(
    tenant_id: str, promotion_id: str, product_id: str, correlation_id: str | None = None
) -> EventEnvelope:
    data = {"promotion_id": promotion_id, "product_id": product_id}
    return _event("PromotionExpired", tenant_id, data, correlation_id)


async def upsert_menu_item(
    writer: MenuWriter,
    publish: EventPublisher,
    tenant_id: str,
    draft: ItemDraft,
    *,
    correlation_id: str | None = None,
) -> MenuItem:
    """Create or replace an item; publishes `MenuItemUpdated`, and availability if it is new
    or changed (ADR-16 E13)."""
    saved = await writer.save_item(tenant_id, draft)
    publish(menu_item_updated(tenant_id, saved.item, correlation_id))
    if saved.created or saved.availability_changed:
        publish(
            menu_item_availability_changed(
                tenant_id, saved.item.product_id, saved.item.is_available, correlation_id
            )
        )
    return saved.item


async def set_item_availability(
    writer: MenuWriter,
    publish: EventPublisher,
    tenant_id: str,
    product_id: str,
    is_available: bool,
    *,
    correlation_id: str | None = None,
) -> bool:
    """Set availability; publishes `MenuItemAvailabilityChanged` on a change. Returns changed."""
    changed = await writer.set_availability(tenant_id, product_id, is_available)
    if changed is None:
        raise ItemNotFoundError(product_id)
    if changed:
        publish(menu_item_availability_changed(tenant_id, product_id, is_available, correlation_id))
    return changed


async def activate_promotion(
    writer: MenuWriter,
    publish: EventPublisher,
    tenant_id: str,
    *,
    promotion_id: str,
    product_id: str,
    discount: int,
    valid_until: datetime,
    now: datetime,
    valid_from: datetime | None = None,
    correlation_id: str | None = None,
) -> None:
    """Create (or reactivate) a promotion and publish `PromotionActivated`."""
    if not 1 <= discount <= 100:
        raise ValueError("discount must be between 1 and 100")
    if valid_until.tzinfo is None or (valid_from is not None and valid_from.tzinfo is None):
        raise ValueError("promotion times must be timezone-aware")
    if valid_until <= now:
        raise ValueError("valid_until must be in the future")
    if valid_from is not None and valid_from >= valid_until:
        raise ValueError("valid_from must be before valid_until")
    if not await writer.item_exists(tenant_id, product_id):
        raise ItemNotFoundError(product_id)
    await writer.save_promotion(
        tenant_id, promotion_id, product_id, discount, valid_from, valid_until
    )
    publish(
        promotion_activated(
            tenant_id, promotion_id, product_id, discount, valid_until, correlation_id
        )
    )


async def expire_promotion(
    writer: MenuWriter,
    publish: EventPublisher,
    tenant_id: str,
    promotion_id: str,
    *,
    now: datetime,
    correlation_id: str | None = None,
) -> bool:
    """End a promotion (early, or because its window passed). Publishes `PromotionExpired`
    once: a promotion already marked expired is left alone and False is returned."""
    promotion = await writer.get_promotion(tenant_id, promotion_id)
    if promotion is None:
        raise PromotionNotFoundError(promotion_id)
    if promotion.expired:
        return False
    await writer.mark_expired(tenant_id, promotion_id, now)
    publish(promotion_expired(tenant_id, promotion_id, promotion.product_id, correlation_id))
    return True


@dataclass
class ExpiryResult:
    expired: list[DuePromotion] = field(default_factory=list)


async def expire_due_promotions(
    writer: MenuWriter, publish: EventPublisher, now: datetime, *, limit: int = 100
) -> ExpiryResult:
    """Expire every promotion whose window has ended and that is still marked active."""
    result = ExpiryResult()
    for due in await writer.due_promotions(now, limit):
        if await expire_promotion(writer, publish, due.tenant_id, due.promotion_id, now=now):
            result.expired.append(due)
    return result

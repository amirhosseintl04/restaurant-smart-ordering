"""Order lifecycle of SAD 10.5 as pure domain rules.

    CREATED --> ACCEPTED --> PREPARING --> READY --> DELIVERED
    CREATED --> CANCELLED        (customer or staff)
    ACCEPTED --> CANCELLED       (staff only, with a reason)

Items may be edited only in `CREATED` (SAD 10.5, ADR-11). The customer may cancel only in
`CREATED`; after acceptance only staff may cancel, with a reason. Staff always gives a reason,
because `OrderCancelled.reason` is null only when the customer cancels (ADR-16). Forward moves
are made by staff (SAD 6.2: the gateway checks the role, Order checks the transition).
"""

from dataclasses import dataclass
from enum import StrEnum

MAX_REASON_LENGTH = 500


class OrderStatus(StrEnum):
    CREATED = "CREATED"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    READY = "READY"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class Actor(StrEnum):
    CUSTOMER = "customer"
    STAFF = "staff"


FORWARD: dict[OrderStatus, OrderStatus] = {
    OrderStatus.CREATED: OrderStatus.ACCEPTED,
    OrderStatus.ACCEPTED: OrderStatus.PREPARING,
    OrderStatus.PREPARING: OrderStatus.READY,
    OrderStatus.READY: OrderStatus.DELIVERED,
}
TERMINAL: frozenset[OrderStatus] = frozenset({OrderStatus.DELIVERED, OrderStatus.CANCELLED})
CANCELLABLE_BY: dict[OrderStatus, frozenset[Actor]] = {
    OrderStatus.CREATED: frozenset({Actor.CUSTOMER, Actor.STAFF}),
    OrderStatus.ACCEPTED: frozenset({Actor.STAFF}),
}


class StatusRuleError(Exception):
    """A lifecycle rule of SAD 10.5 was violated."""


class OrderNotEditableError(StatusRuleError):
    def __init__(self, status: OrderStatus) -> None:
        super().__init__(f"items can be edited only in CREATED, not in {status}")
        self.status = status


class InvalidTransitionError(StatusRuleError):
    def __init__(self, current: OrderStatus, target: OrderStatus) -> None:
        super().__init__(f"{current} cannot move to {target}")
        self.current = current
        self.target = target


class CancelNotAllowedError(StatusRuleError):
    def __init__(self, status: OrderStatus, actor: Actor) -> None:
        super().__init__(f"{actor} cannot cancel an order in {status}")
        self.status = status
        self.actor = actor


class ReasonRequiredError(StatusRuleError):
    def __init__(self) -> None:
        super().__init__(f"staff must give a cancellation reason of 1 to {MAX_REASON_LENGTH} chars")


@dataclass(frozen=True)
class StatusChange:
    """One accepted transition, as recorded in `order_status_history`."""

    from_status: OrderStatus
    to_status: OrderStatus
    actor: Actor
    reason: str | None = None


def is_editable(status: OrderStatus) -> bool:
    return status is OrderStatus.CREATED


def ensure_editable(status: OrderStatus) -> None:
    if not is_editable(status):
        raise OrderNotEditableError(status)


def allowed_targets(status: OrderStatus) -> frozenset[OrderStatus]:
    """Every status reachable in one step from `status`, by any actor."""
    targets = set()
    if status in FORWARD:
        targets.add(FORWARD[status])
    if status in CANCELLABLE_BY:
        targets.add(OrderStatus.CANCELLED)
    return frozenset(targets)


def advance(current: OrderStatus, target: OrderStatus, actor: Actor) -> StatusChange:
    """A forward move (`OrderStatusChanged`); only staff moves an order forward."""
    if target is OrderStatus.CANCELLED or FORWARD.get(current) is not target:
        raise InvalidTransitionError(current, target)
    if actor is not Actor.STAFF:
        raise InvalidTransitionError(current, target)
    return StatusChange(current, target, actor)


def _normalized_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    reason = reason.strip()
    return reason or None


def cancel(current: OrderStatus, actor: Actor, reason: str | None = None) -> StatusChange:
    """A cancellation (`OrderCancelled`) under the rules of SAD 10.5."""
    if actor not in CANCELLABLE_BY.get(current, frozenset()):
        raise CancelNotAllowedError(current, actor)
    reason = _normalized_reason(reason)
    if reason is not None and len(reason) > MAX_REASON_LENGTH:
        raise ReasonRequiredError
    if actor is Actor.STAFF and reason is None:
        raise ReasonRequiredError
    return StatusChange(current, OrderStatus.CANCELLED, actor, reason)


def transition(
    current: OrderStatus, target: OrderStatus, actor: Actor, reason: str | None = None
) -> StatusChange:
    """Any status change: a cancellation or a forward move."""
    if target is OrderStatus.CANCELLED:
        return cancel(current, actor, reason)
    return advance(current, target, actor)

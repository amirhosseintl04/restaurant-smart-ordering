"""Local view of a restaurant's subscription state, fed by `restaurant.*` events (SAD 6.2).

Order decides whether a restaurant accepts new or changed orders (SAD 6.2: "Whether the
restaurant's subscription is active"). A tenant never seen is treated as active: Iteration 1
has no registration flow, so tenants such as the seeded `rest_42` never send
`RestaurantRegistered`. Events may arrive out of order (retry queues), so the newer fact
(`occurred_at`) wins and an older one is ignored.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class TenantStatus(StrEnum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"


@dataclass(frozen=True)
class TenantState:
    status: TenantStatus
    changed_at: datetime
    reason: str | None = None


def accepts_orders(state: TenantState | None) -> bool:
    """A never-seen tenant accepts orders (Iteration 1 assumption, see module doc)."""
    return state is None or state.status is TenantStatus.ACTIVE


def apply_fact(current: TenantState | None, fact: TenantState) -> TenantState | None:
    """The state to store after `fact`, or None when `fact` is older than what is stored."""
    if current is not None and fact.changed_at < current.changed_at:
        return None
    return fact

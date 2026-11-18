"""Restaurant (tenant) aggregate and its registration rules (SAD 4.2, 8.2).

Pure Python: no framework, database or broker imports. The restaurant ID is the tenant ID of
the platform, so it follows the opaque identifier rule of `contracts/events/common.schema.json`.
"""

import re
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

RESTAURANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PLAN_CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
NAME_MAX_LENGTH = 200
REGISTERED_EVENT_TYPE = "RestaurantRegistered"


class RestaurantStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"


class InvalidRestaurantError(ValueError):
    """A registration input breaks a domain rule."""


def new_restaurant_id() -> str:
    return f"rest_{uuid.uuid4().hex}"


@dataclass(frozen=True)
class Restaurant:
    id: str
    name: str
    plan: str
    status: RestaurantStatus

    @property
    def tenant_id(self) -> str:
        """A restaurant is a tenant; its ID is the `tenant_id` of all its data (SAD 8.2)."""
        return self.id

    def registered_event_data(self) -> dict[str, Any]:
        """The `data` of `RestaurantRegistered` v1 (SAD 7.2)."""
        return {"restaurant_id": self.id, "name": self.name, "plan": self.plan}


def register(name: str, plan: str, restaurant_id: str | None = None) -> Restaurant:
    """Validate the inputs and return a new, active restaurant.

    The name is trimmed and must hold 1 to 200 characters; the plan is a lowercase plan code
    such as `basic`; an explicit ID must be a URL-safe opaque identifier.
    """
    clean_name = name.strip()
    if not clean_name:
        raise InvalidRestaurantError("name must not be empty")
    if len(clean_name) > NAME_MAX_LENGTH:
        raise InvalidRestaurantError(f"name must be at most {NAME_MAX_LENGTH} characters")
    if not PLAN_CODE_PATTERN.fullmatch(plan):
        raise InvalidRestaurantError(f"invalid plan code {plan!r}")
    rid = restaurant_id if restaurant_id is not None else new_restaurant_id()
    if not RESTAURANT_ID_PATTERN.fullmatch(rid):
        raise InvalidRestaurantError(f"invalid restaurant id {rid!r}")
    return Restaurant(id=rid, name=clean_name, plan=plan, status=RestaurantStatus.ACTIVE)

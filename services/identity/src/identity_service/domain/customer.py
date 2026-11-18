"""Member customer and channel identity (SAD 4.2, 8.1; `Customer` in `identity.yaml`).

Pure Python: no framework, no database. A member customer belongs to exactly one restaurant
(tenant) and is known through one or more channel identities, e.g. the Bale user ID (SAD 2.4).
A Bale member who later uses web chat stays the same customer with a second channel identity.
"""

import re
from dataclasses import dataclass
from datetime import datetime

# `Channel` in the contract: an open value, not an enum (QA-M1).
CHANNEL_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# `Id` in the contract.
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EXTERNAL_USER_ID_MAX_LENGTH = 128
DISPLAY_NAME_MAX_LENGTH = 100


class InvalidCustomerError(ValueError):
    """A value breaks a rule of the customer model."""


class CustomerNotFoundError(Exception):
    """No member customer with this channel identity in this tenant (a guest)."""


def _require_id(value: str, field: str) -> None:
    if not ID_PATTERN.match(value):
        raise InvalidCustomerError(f"{field} must match {ID_PATTERN.pattern}")


@dataclass(frozen=True, slots=True)
class ChannelIdentity:
    """Who a customer is in one channel: channel name plus the channel's user ID."""

    channel: str
    external_user_id: str

    def __post_init__(self) -> None:
        if not CHANNEL_PATTERN.match(self.channel):
            raise InvalidCustomerError(f"channel must match {CHANNEL_PATTERN.pattern}")
        if not 1 <= len(self.external_user_id) <= EXTERNAL_USER_ID_MAX_LENGTH:
            raise InvalidCustomerError(
                f"external_user_id must have 1 to {EXTERNAL_USER_ID_MAX_LENGTH} characters"
            )


@dataclass(frozen=True, slots=True)
class Customer:
    """A member customer of one tenant, independent of any channel."""

    customer_id: str
    tenant_id: str
    display_name: str | None
    registered_at: datetime

    def __post_init__(self) -> None:
        _require_id(self.customer_id, "customer_id")
        _require_id(self.tenant_id, "tenant_id")
        if self.display_name is not None and len(self.display_name) > DISPLAY_NAME_MAX_LENGTH:
            raise InvalidCustomerError(
                f"display_name must have at most {DISPLAY_NAME_MAX_LENGTH} characters"
            )
        if self.registered_at.tzinfo is None:
            raise InvalidCustomerError("registered_at must be timezone-aware")


@dataclass(frozen=True, slots=True)
class IdentifiedCustomer:
    """A customer as recognised through one of its channel identities (the lookup result)."""

    customer: Customer
    identity: ChannelIdentity

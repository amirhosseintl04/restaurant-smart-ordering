"""Response schemas of `contracts/openapi/identity.yaml` (SAD 11.1, 11.3)."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from identity_service.domain.customer import IdentifiedCustomer

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
CHANNEL_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"


class CustomerOut(BaseModel):
    """`Customer`: member-customer profile."""

    customer_id: str = Field(pattern=ID_PATTERN)
    channel: str = Field(pattern=CHANNEL_PATTERN)
    external_user_id: str = Field(min_length=1, max_length=128)
    display_name: str | None = Field(max_length=100)
    registered_at: datetime

    @classmethod
    def from_domain(cls, found: IdentifiedCustomer) -> "CustomerOut":
        return cls(
            customer_id=found.customer.customer_id,
            channel=found.identity.channel,
            external_user_id=found.identity.external_user_id,
            display_name=found.customer.display_name,
            registered_at=found.customer.registered_at,
        )


class Problem(BaseModel):
    """`Problem`: RFC 9457 problem details, documented only (the platform handlers build it)."""

    type: str
    title: str
    status: int = Field(ge=400, le=599)
    detail: str | None = None
    instance: str | None = None
    correlation_id: str
    errors: list[dict[str, str]] | None = None


def problem_response(description: str) -> dict[str, Any]:
    """An OpenAPI response entry with an `application/problem+json` body."""
    return {
        "description": description,
        "content": {"application/problem+json": {"schema": Problem.model_json_schema()}},
    }

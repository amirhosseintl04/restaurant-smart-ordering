"""Event envelope of SAD 7.1 (`contracts/events/envelope.schema.json`).

The envelope is closed (unknown envelope fields are rejected) and `data` is open (consumers
ignore unknown payload fields, SAD 7.4 rule 1). `occurred_at` is UTC and serialized with the
`Z` suffix. The per-event `data` schemas belong to the services that publish or consume them;
this module knows only the envelope.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_serializer, field_validator

from platform_lib.context import current_correlation_id, new_correlation_id

Producer = Literal[
    "identity-service",
    "restaurant-service",
    "catalog-service",
    "conversation-service",
    "order-service",
]


def utc_now() -> datetime:
    return datetime.now(UTC)


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: uuid.UUID
    event_type: str = Field(pattern=r"^[A-Z][A-Za-z0-9]*$")
    event_version: StrictInt = Field(ge=1)
    occurred_at: datetime
    producer: Producer
    tenant_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    correlation_id: str = Field(min_length=1, max_length=128)
    data: dict[str, Any]

    @field_validator("occurred_at", mode="before")
    @classmethod
    def _require_utc(cls, value: Any) -> Any:
        # The schema says `type: string`; pydantic would otherwise accept a Unix timestamp.
        if not isinstance(value, str | datetime):
            raise ValueError("occurred_at must be an ISO-8601 string")
        if isinstance(value, str) and not value.endswith("Z"):
            raise ValueError("occurred_at must be UTC with the 'Z' suffix")
        if isinstance(value, datetime) and value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value

    @field_validator("occurred_at")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(UTC)

    @field_serializer("occurred_at")
    def _serialize_occurred_at(self, value: datetime) -> str:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")

    @classmethod
    def new(
        cls,
        *,
        event_type: str,
        data: dict[str, Any],
        producer: str,
        tenant_id: str,
        event_version: int = 1,
        correlation_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> "EventEnvelope":
        """A new event with a fresh `event_id`; the correlation ID defaults to the context.

        Pass `producer=settings.service_name`; only the five publishing services are accepted.
        """
        return cls(
            event_id=uuid.uuid4(),
            event_type=event_type,
            event_version=event_version,
            occurred_at=occurred_at or utc_now(),
            producer=producer,  # type: ignore[arg-type]  # validated against Producer
            tenant_id=tenant_id,
            correlation_id=correlation_id or current_correlation_id() or new_correlation_id(),
            data=data,
        )

    def to_json(self) -> dict[str, Any]:
        """The message body as a JSON-ready dict (what the outbox stores and the relay sends)."""
        return self.model_dump(mode="json")

    def to_bytes(self) -> bytes:
        return self.model_dump_json().encode("utf-8")


def parse_envelope(body: bytes | str | dict[str, Any]) -> EventEnvelope:
    """Validate an incoming message; raises `pydantic.ValidationError` when it is malformed."""
    if isinstance(body, dict):
        return EventEnvelope.model_validate(body)
    return EventEnvelope.model_validate_json(body)

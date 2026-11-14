"""Request and event context: correlation, tenant and event IDs (SAD 8.2, 13.2).

The values live in context variables, so they follow the current request or event across
`await` points, and are mirrored into structlog's context so every log line carries them.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

import structlog

CORRELATION_ID_HEADER = "X-Correlation-Id"
TENANT_ID_HEADER = "X-Tenant-Id"

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_tenant_id: ContextVar[str | None] = ContextVar("tenant_id", default=None)
_event_id: ContextVar[str | None] = ContextVar("event_id", default=None)


def new_correlation_id() -> str:
    """A fresh correlation ID for a request or job that arrived without one."""
    return f"c-{uuid.uuid4().hex}"


def current_correlation_id() -> str | None:
    return _correlation_id.get()


def current_tenant_id() -> str | None:
    return _tenant_id.get()


def current_event_id() -> str | None:
    return _event_id.get()


@contextmanager
def bound_context(
    *,
    correlation_id: str | None = None,
    tenant_id: str | None = None,
    event_id: str | None = None,
) -> Iterator[None]:
    """Bind the given IDs for the duration of the block; IDs passed as None keep their value."""
    values = {"correlation_id": correlation_id, "tenant_id": tenant_id, "event_id": event_id}
    variables = {"correlation_id": _correlation_id, "tenant_id": _tenant_id, "event_id": _event_id}
    tokens = []
    log_values = {}
    for name, value in values.items():
        if value is not None:
            tokens.append((variables[name], variables[name].set(value)))
            log_values[name] = value
    log_tokens = structlog.contextvars.bind_contextvars(**log_values)
    try:
        yield
    finally:
        structlog.contextvars.reset_contextvars(**log_tokens)
        for variable, token in reversed(tokens):
            variable.reset(token)

"""Outgoing internal HTTP calls that propagate `X-Correlation-Id` and `X-Tenant-Id`.

Internal callers (Conversation → Order → Catalog, SAD 6.1) must pass the tenant and the
correlation ID on (SAD 8.2, 13.2). The values are taken from the current request or event
context unless given explicitly. Timeouts are set per call site (SAD 6.3: Order → Catalog 2 s,
Conversation → Order 3 s).
"""

import httpx

from platform_lib.context import (
    CORRELATION_ID_HEADER,
    TENANT_ID_HEADER,
    current_correlation_id,
    current_tenant_id,
)


def propagation_headers(
    *, tenant_id: str | None = None, correlation_id: str | None = None
) -> dict[str, str]:
    """Headers for an internal request; explicit values win over the bound context."""
    headers: dict[str, str] = {}
    tenant = tenant_id or current_tenant_id()
    correlation = correlation_id or current_correlation_id()
    if tenant:
        headers[TENANT_ID_HEADER] = tenant
    if correlation:
        headers[CORRELATION_ID_HEADER] = correlation
    return headers


async def _add_context_headers(request: httpx.Request) -> None:
    for name, value in propagation_headers().items():
        request.headers.setdefault(name, value)


def internal_client(base_url: str, timeout_s: float, **kwargs: object) -> httpx.AsyncClient:
    """An `httpx.AsyncClient` that adds the context headers to every request it sends.

    Headers set explicitly on a request are kept. Create one client per upstream at start-up
    and close it in the lifespan.
    """
    hooks = kwargs.pop("event_hooks", None) or {}
    assert isinstance(hooks, dict)
    request_hooks = [_add_context_headers, *hooks.get("request", [])]
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout_s,
        event_hooks={**hooks, "request": request_hooks},
        **kwargs,  # type: ignore[arg-type]
    )

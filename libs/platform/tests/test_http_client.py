"""Outgoing internal calls propagate X-Tenant-Id and X-Correlation-Id (SAD 8.2, 13.2)."""

import asyncio

import httpx

from platform_lib.context import bound_context
from platform_lib.http_client import internal_client, propagation_headers


def test_headers_come_from_the_bound_context() -> None:
    assert propagation_headers() == {}
    with bound_context(correlation_id="c-1", tenant_id="rest_42"):
        assert propagation_headers() == {"X-Tenant-Id": "rest_42", "X-Correlation-Id": "c-1"}
        assert propagation_headers(tenant_id="rest_7")["X-Tenant-Id"] == "rest_7"


def test_client_adds_context_headers_to_every_request() -> None:
    received: list[httpx.Headers] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        received.append(request.headers)
        return httpx.Response(200, json={})

    async def call() -> None:
        async with internal_client(
            "http://catalog-svc:8000", 2.0, transport=httpx.MockTransport(upstream)
        ) as client:
            with bound_context(correlation_id="c-7d1e3a90", tenant_id="rest_42"):
                await client.post("/internal/catalog/price-quote", json={})
                await client.get("/x", headers={"X-Tenant-Id": "explicit"})

    asyncio.run(call())
    assert received[0]["x-tenant-id"] == "rest_42"
    assert received[0]["x-correlation-id"] == "c-7d1e3a90"
    assert received[1]["x-tenant-id"] == "explicit"


def test_client_timeout_is_set() -> None:
    client = internal_client("http://order-svc:8000", 3.0)
    assert client.timeout.read == 3.0
    asyncio.run(client.aclose())

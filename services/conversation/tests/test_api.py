"""HTTP behaviour of `POST /v1/chat/messages` with Order mocked by `httpx.MockTransport`."""

import asyncio
import json

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from conversation_service.domain.chat import (
    RejectionReason,
    clarification_reply,
)
from conversation_service.domain.suggestions import SUGGESTION_NOT_VALID_REPLY
from conversation_service.infrastructure.models import MessageRow, SessionRow

TENANT = "rest_42"
CHAT = "/v1/chat/messages"
HEADERS = {"X-Tenant-Id": TENANT, "X-Correlation-Id": "c-7d1e3a90"}
TEXT = {
    "channel": "bale",
    "external_user_id": "98123456",
    "message_id": "bale-msg-55120",
    "text": "دو تا همبر مرغ با یه نوشابه خانواده",
}
ACTION = {
    "channel": "bale",
    "external_user_id": "98123456",
    "message_id": "bale-msg-55121",
    "action_id": "accept_suggestion",
    "suggestion_id": "sg_77",
}


def rows(engine: AsyncEngine, model: type) -> list:
    async def main() -> list:
        async with engine.connect() as connection:
            return list((await connection.execute(select(model))).all())

    return asyncio.run(main())


def test_text_places_order_and_replies_from_order_response(client: TestClient, fake_order) -> None:
    response = client.post(CHAT, json=TEXT, headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["reply"] == (
        "سفارشت ثبت شد: ۲ همبرگر مرغ و ۱ نوشابه خانواده. جمع کل: ۴۱۰٬۰۰۰ تومان."
    )
    assert body["order"] == {
        "order_id": "ord_501",
        "status": "CREATED",
        "items": [
            {"product_id": "p_12", "name": "همبرگر مرغ", "qty": 2, "unit_price": 185000},
            {"product_id": "p_31", "name": "نوشابه خانواده", "qty": 1, "unit_price": 40000},
        ],
        "total": 410000,
        "currency": "IRT",
    }
    assert body["suggestion"] is None
    assert body["quick_replies"] == []
    assert body["session_id"].startswith("s_")
    assert response.headers["X-Correlation-Id"] == "c-7d1e3a90"


def test_order_request_carries_headers_key_and_fixed_items(client: TestClient, fake_order) -> None:
    client.post(CHAT, json=TEXT, headers=HEADERS)
    (request,) = fake_order.requests
    assert request.method == "POST"
    assert str(request.url) == "http://order-svc:8000/internal/orders"
    assert request.headers["X-Tenant-Id"] == TENANT
    assert request.headers["X-Correlation-Id"] == "c-7d1e3a90"
    assert request.headers["Idempotency-Key"] == "bale:98123456:bale-msg-55120"
    assert json.loads(request.content) == {
        "customer_ref": "bale:98123456",
        "items": [{"product_id": "p_12", "qty": 2}, {"product_id": "p_31", "qty": 1}],
    }


def test_generated_correlation_id_is_propagated(client: TestClient, fake_order) -> None:
    response = client.post(CHAT, json=TEXT, headers={"X-Tenant-Id": TENANT})
    assert response.status_code == 200
    generated = response.headers["X-Correlation-Id"]
    assert fake_order.requests[0].headers["X-Correlation-Id"] == generated


def test_resent_message_reuses_key_session_and_order(
    client: TestClient, fake_order, engine: AsyncEngine
) -> None:
    first = client.post(CHAT, json=TEXT, headers=HEADERS).json()
    second = client.post(CHAT, json=TEXT, headers=HEADERS).json()
    assert first == second
    assert [r.headers["Idempotency-Key"] for r in fake_order.requests] == [
        "bale:98123456:bale-msg-55120"
    ] * 2
    assert len(fake_order.orders) == 1
    assert len(rows(engine, SessionRow)) == 1
    directions = sorted(row.direction for row in rows(engine, MessageRow))
    assert directions == ["in", "out"]


def test_new_message_same_user_reuses_session(client: TestClient, engine: AsyncEngine) -> None:
    first = client.post(CHAT, json=TEXT, headers=HEADERS).json()
    second = client.post(CHAT, json=TEXT | {"message_id": "bale-msg-2"}, headers=HEADERS).json()
    assert first["session_id"] == second["session_id"]
    assert second["order"]["order_id"] == "ord_502"
    assert len(rows(engine, MessageRow)) == 4


def test_sessions_are_per_tenant(client: TestClient, engine: AsyncEngine) -> None:
    mine = client.post(CHAT, json=TEXT, headers=HEADERS).json()
    theirs = client.post(CHAT, json=TEXT, headers={"X-Tenant-Id": "rest_99"}).json()
    assert mine["session_id"] != theirs["session_id"]
    assert {row.tenant_id for row in rows(engine, SessionRow)} == {TENANT, "rest_99"}


def test_messages_are_stored_with_tenant_and_order(client: TestClient, engine: AsyncEngine) -> None:
    client.post(CHAT, json=TEXT, headers=HEADERS)
    by_direction = {row.direction: row for row in rows(engine, MessageRow)}
    assert by_direction["in"].text == TEXT["text"]
    assert by_direction["in"].channel_message_id == "bale-msg-55120"
    assert by_direction["out"].order_id == "ord_501"
    assert {row.tenant_id for row in by_direction.values()} == {TENANT}


def _problem(status: int, slug: str, **extra: object) -> httpx.Response:
    body = {"type": f"https://api.example.com/problems/{slug}", "title": slug, "status": status}
    return httpx.Response(
        status, json=body | extra, headers={"Content-Type": "application/problem+json"}
    )


def test_order_409_becomes_clarification(client: TestClient, fake_order) -> None:
    fake_order.respond = lambda _: _problem(409, "item-unavailable", unavailable_items=["p_31"])
    response = client.post(CHAT, json=TEXT, headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["order"] is None
    assert body["reply"] == clarification_reply(RejectionReason.ITEM_UNAVAILABLE)
    assert body["quick_replies"] == []


def test_order_422_becomes_clarification(client: TestClient, fake_order) -> None:
    fake_order.respond = lambda _: _problem(422, "unknown-item", unknown_items=["p_31"])
    body = client.post(CHAT, json=TEXT, headers=HEADERS).json()
    assert body["order"] is None
    assert body["reply"] == clarification_reply(RejectionReason.INVALID_ORDER)


def test_order_403_becomes_suspended_reply(client: TestClient, fake_order) -> None:
    fake_order.respond = lambda _: _problem(403, "restaurant-suspended")
    body = client.post(CHAT, json=TEXT, headers=HEADERS).json()
    assert body["reply"] == clarification_reply(RejectionReason.RESTAURANT_SUSPENDED)


def _assert_upstream_unavailable(response: httpx.Response) -> None:
    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["type"] == "https://api.example.com/problems/upstream-unavailable"
    assert body["instance"] == CHAT
    assert body["correlation_id"] == response.headers["X-Correlation-Id"]


def test_order_unreachable_is_503(client: TestClient, fake_order) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    fake_order.respond = refuse
    _assert_upstream_unavailable(client.post(CHAT, json=TEXT, headers=HEADERS))


def test_order_timeout_is_503(client: TestClient, fake_order) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    fake_order.respond = slow
    _assert_upstream_unavailable(client.post(CHAT, json=TEXT, headers=HEADERS))


def test_order_5xx_is_503(client: TestClient, fake_order) -> None:
    fake_order.respond = lambda _: _problem(503, "upstream-unavailable")
    _assert_upstream_unavailable(client.post(CHAT, json=TEXT, headers=HEADERS))


def test_order_invalid_body_is_503(client: TestClient, fake_order) -> None:
    fake_order.respond = lambda _: httpx.Response(201, json={"order_id": "ord_1"})
    _assert_upstream_unavailable(client.post(CHAT, json=TEXT, headers=HEADERS))


def test_order_client_timeout_is_three_seconds(client: TestClient) -> None:
    timeout = client.app.state.orders._client.timeout
    assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == (3.0,) * 4


def test_action_with_unknown_suggestion_is_not_valid_anymore(
    client: TestClient, fake_order
) -> None:
    response = client.post(CHAT, json=ACTION, headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["reply"] == SUGGESTION_NOT_VALID_REPLY
    assert body["order"] is None
    assert body["suggestion"] is None
    assert body["quick_replies"] == []
    assert fake_order.requests == []


def test_missing_tenant_is_400(client: TestClient, fake_order) -> None:
    response = client.post(CHAT, json=TEXT)
    assert response.status_code == 400
    assert response.json()["type"] == "https://api.example.com/problems/tenant-required"
    assert fake_order.requests == []


def test_text_over_500_characters_is_422(client: TestClient, fake_order) -> None:
    response = client.post(CHAT, json=TEXT | {"text": "ا" * 501}, headers=HEADERS)
    assert response.status_code == 422
    body = response.json()
    assert body["type"] == "https://api.example.com/problems/validation-error"
    assert [e["pointer"] for e in body["errors"]] == ["body.text"]
    assert fake_order.requests == []


def test_text_of_500_characters_is_accepted(client: TestClient) -> None:
    response = client.post(CHAT, json=TEXT | {"text": "ا" * 500}, headers=HEADERS)
    assert response.status_code == 200


def test_text_and_action_together_is_422(client: TestClient) -> None:
    body = TEXT | {"action_id": "accept_suggestion", "suggestion_id": "sg_77"}
    assert client.post(CHAT, json=body, headers=HEADERS).status_code == 422


def test_action_without_suggestion_is_422(client: TestClient) -> None:
    body = {k: v for k, v in ACTION.items() if k != "suggestion_id"}
    assert client.post(CHAT, json=body, headers=HEADERS).status_code == 422


def test_unknown_field_is_422(client: TestClient) -> None:
    assert client.post(CHAT, json=TEXT | {"price": 1}, headers=HEADERS).status_code == 422


def test_invalid_channel_is_422(client: TestClient) -> None:
    assert client.post(CHAT, json=TEXT | {"channel": "Bale"}, headers=HEADERS).status_code == 422


def test_health_live(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}

"""Suggestion flow through the HTTP route: SQLite, a fake MenuReader and Order mocked by
`httpx.MockTransport` (accept adds the item and the delta comes from Order's totals)."""

import asyncio
import json
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from conversation_service.api.app import build_app
from conversation_service.api.settings import ConversationSettings
from conversation_service.application.retrieval import Candidate
from conversation_service.domain.suggestions import (
    DECLINED_REPLY,
    SUGGESTION_NOT_VALID_REPLY,
    Complement,
    MenuProduct,
    Promotion,
)
from conversation_service.infrastructure.models import Outbox
from conversation_service.infrastructure.suggestion_models import SuggestionRow

TENANT = "rest_42"
CHAT = "/v1/chat/messages"
HEADERS = {"X-Tenant-Id": TENANT, "X-Correlation-Id": "c-7d1e3a90"}
EVENTS_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
USER = "98123456"
TEXT = "دو تا همبر مرغ با یه نوشابه خانواده"
PRICES = {"p_12": 185000, "p_31": 40000, "p_44": 50000, "p_50": 25000}
ALIASES = {"p_12": ("همبر مرغ",), "p_31": ("نوشابه",), "p_44": ("سیب زمینی",), "p_50": ()}

MENU = {
    "p_12": MenuProduct("p_12", "همبرگر مرغ", True, (Complement("p_44", 1), Complement("p_50", 2))),
    "p_31": MenuProduct("p_31", "نوشابه خانواده", True),
    "p_44": MenuProduct("p_44", "سیب‌زمینی سرخ‌کرده", True, promotion=Promotion("pr_1", 20)),
    "p_50": MenuProduct("p_50", "دوغ", True),
}


class FakeMenu:
    def __init__(self) -> None:
        self.products = dict(MENU)
        self.calls: list[str] = []

    async def get_products(
        self, tenant_id: str, product_ids: Collection[str]
    ) -> Sequence[MenuProduct]:
        self.calls.append(tenant_id)
        return [self.products[i] for i in sorted(product_ids) if i in self.products]

    async def list_promoted(self, tenant_id: str) -> Sequence[MenuProduct]:
        return [p for p in self.products.values() if p.promotion]


class FakeRetriever:
    async def retrieve(self, tenant_id: str, text: str, *, top_k: int = 8) -> list[Candidate]:
        return [
            Candidate(p, MENU[p].name, ALIASES[p], PRICES[p], True, None, None, rank, "lexical")
            for rank, p in enumerate(MENU, start=1)
        ]


def make_client(engine: AsyncEngine, fake_order, menu_reader=None) -> TestClient:
    settings = ConversationSettings(
        service_name="conversation-service",
        database_url="sqlite://",
        order_base_url="http://order-svc:8000",
    )
    app = build_app(
        settings,
        engine=engine,
        order_transport=httpx.MockTransport(fake_order),
        menu_reader=menu_reader,
        retriever=FakeRetriever(),
        connect_broker=False,
        configure_logs=False,
    )
    return TestClient(app)


def text(message_id: str, user: str = USER) -> dict:
    return {"channel": "bale", "external_user_id": user, "message_id": message_id, "text": TEXT}


def action(message_id: str, action_id: str, suggestion_id: str, user: str = USER) -> dict:
    return {
        "channel": "bale",
        "external_user_id": user,
        "message_id": message_id,
        "action_id": action_id,
        "suggestion_id": suggestion_id,
    }


@pytest.fixture
def menu() -> FakeMenu:
    return FakeMenu()


@pytest.fixture
def client(engine: AsyncEngine, fake_order, menu: FakeMenu) -> Iterator[TestClient]:
    with make_client(engine, fake_order, menu_reader=menu) as test_client:
        yield test_client


def validator(event_type: str) -> Draft202012Validator:
    registry = Registry().with_resources(
        (p.name, Resource.from_contents(json.loads(p.read_text("utf-8"))))
        for p in EVENTS_DIR.glob("*.schema.json")
    )
    schema = json.loads((EVENTS_DIR / f"{event_type}.schema.json").read_text("utf-8"))
    return Draft202012Validator(schema, registry=registry)


def outbox(engine: AsyncEngine) -> list[dict]:
    async def main() -> list[dict]:
        async with engine.connect() as connection:
            rows = (await connection.execute(select(Outbox).order_by(Outbox.created_at))).all()
            return [dict(r._mapping) for r in rows]

    return asyncio.run(main())


def suggestion_rows(engine: AsyncEngine) -> list:
    async def main() -> list:
        async with engine.connect() as connection:
            return list((await connection.execute(select(SuggestionRow))).all())

    return asyncio.run(main())


def place(client: TestClient, message_id: str = "m-1", user: str = USER) -> dict:
    response = client.post(CHAT, json=text(message_id, user), headers=HEADERS)
    assert response.status_code == 200
    return response.json()


def test_order_reply_carries_suggestion_and_quick_replies(client: TestClient, engine) -> None:
    body = place(client)
    assert body["suggestion"]["type"] == "promotion"
    assert body["suggestion"]["product_id"] == "p_44"
    assert body["quick_replies"] == [
        {"action_id": "accept_suggestion", "label": "آره، اضافه کن"},
        {"action_id": "decline_suggestion", "label": "نه، ممنون"},
    ]
    assert "سیب‌زمینی سرخ‌کرده امروز ۲۰٪ تخفیف داره" in body["reply"]
    assert body["order"]["total"] == 410000
    [row] = suggestion_rows(engine)
    assert (row.tenant_id, row.status, row.order_id) == (TENANT, "shown", "ord_501")
    [event] = outbox(engine)
    assert event["event_type"] == "SuggestionShown"
    assert event["routing_key"] == "suggestion.shown"
    validator("SuggestionShown").validate(event["payload"])
    assert event["payload"]["data"] == {
        "suggestion_id": body["suggestion"]["suggestion_id"],
        "order_id": "ord_501",
        "type": "promotion",
        "product_id": "p_44",
    }
    assert event["correlation_id"] == "c-7d1e3a90"


def test_without_menu_reader_no_suggestion(engine: AsyncEngine, fake_order) -> None:
    with make_client(engine, fake_order) as plain:
        body = place(plain)
    assert body["suggestion"] is None
    assert body["quick_replies"] == []
    assert suggestion_rows(engine) == []
    assert outbox(engine) == []


def test_resent_message_gets_the_same_offer(client: TestClient, engine) -> None:
    first = place(client)
    again = place(client)
    assert again["suggestion"] == first["suggestion"]
    assert len(suggestion_rows(engine)) == 1
    assert len(outbox(engine)) == 1


def test_accept_adds_item_and_delta_comes_from_order(
    client: TestClient, engine, fake_order
) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    response = client.post(
        CHAT, json=action("m-2", "accept_suggestion", suggestion_id), headers=HEADERS
    )
    assert response.status_code == 200
    body = response.json()
    assert body["reply"] == ("سیب‌زمینی سرخ‌کرده به سفارشت اضافه شد. جمع کل جدید: ۴۶۰٬۰۰۰ تومان.")
    assert body["order"]["total"] == 460000
    assert {i["product_id"] for i in body["order"]["items"]} == {"p_12", "p_31", "p_44"}
    assert body["suggestion"] is None
    patch = next(r for r in fake_order.requests if r.method == "PATCH")
    assert patch.url.path == "/internal/orders/ord_501/items"
    assert json.loads(patch.content) == {"changes": [{"op": "add", "product_id": "p_44", "qty": 1}]}
    assert patch.headers["Idempotency-Key"] == f"bale:{USER}:m-2:accept_suggestion"
    assert patch.headers["X-Tenant-Id"] == TENANT
    [row] = suggestion_rows(engine)
    assert row.status == "accepted"
    assert row.resolved_at is not None
    accepted = [e for e in outbox(engine) if e["event_type"] == "SuggestionAccepted"]
    assert len(accepted) == 1
    validator("SuggestionAccepted").validate(accepted[0]["payload"])
    assert accepted[0]["payload"]["data"] == {
        "suggestion_id": suggestion_id,
        "order_id": "ord_501",
        "added_amount": 50000,
    }


def test_accept_replay_does_nothing_twice(client: TestClient, engine, fake_order) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    message = action("m-2", "accept_suggestion", suggestion_id)
    client.post(CHAT, json=message, headers=HEADERS)
    replay = client.post(CHAT, json=message, headers=HEADERS)
    assert replay.status_code == 200
    assert replay.json()["reply"] == SUGGESTION_NOT_VALID_REPLY
    assert sum(1 for r in fake_order.requests if r.method == "PATCH") == 1
    assert fake_order.patched  # one stored result, total unchanged by a second add
    order = next(iter(fake_order.orders.values()))
    assert order["total"] == 460000
    events = [e["event_type"] for e in outbox(engine)]
    assert events.count("SuggestionAccepted") == 1


def test_decline_marks_declined_and_emits_event(client: TestClient, engine, fake_order) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    calls_before = len(fake_order.requests)
    response = client.post(
        CHAT, json=action("m-2", "decline_suggestion", suggestion_id), headers=HEADERS
    )
    assert response.json()["reply"] == DECLINED_REPLY
    assert response.json()["order"] is None
    assert len(fake_order.requests) == calls_before  # no Order call
    [row] = suggestion_rows(engine)
    assert row.status == "declined"
    declined = [e for e in outbox(engine) if e["event_type"] == "SuggestionDeclined"]
    assert len(declined) == 1
    validator("SuggestionDeclined").validate(declined[0]["payload"])
    assert declined[0]["payload"]["data"] == {
        "suggestion_id": suggestion_id,
        "order_id": "ord_501",
    }
    # replay: no second event, not valid anymore
    replay = client.post(
        CHAT, json=action("m-2", "decline_suggestion", suggestion_id), headers=HEADERS
    )
    assert replay.json()["reply"] == SUGGESTION_NOT_VALID_REPLY
    assert len([e for e in outbox(engine) if e["event_type"] == "SuggestionDeclined"]) == 1


def test_accept_after_decline_is_not_valid(client: TestClient, fake_order) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    client.post(CHAT, json=action("m-2", "decline_suggestion", suggestion_id), headers=HEADERS)
    response = client.post(
        CHAT, json=action("m-3", "accept_suggestion", suggestion_id), headers=HEADERS
    )
    assert response.json()["reply"] == SUGGESTION_NOT_VALID_REPLY
    assert not any(r.method == "PATCH" for r in fake_order.requests)


def test_action_of_another_session_is_not_valid(client: TestClient, fake_order) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    calls_before = len(fake_order.requests)
    response = client.post(
        CHAT,
        json=action("m-9", "accept_suggestion", suggestion_id, user="55555"),
        headers=HEADERS,
    )
    assert response.json()["reply"] == SUGGESTION_NOT_VALID_REPLY
    assert len(fake_order.requests) == calls_before


def test_action_of_another_tenant_is_not_valid(client: TestClient, engine, fake_order) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    calls_before = len(fake_order.requests)
    response = client.post(
        CHAT,
        json=action("m-2", "accept_suggestion", suggestion_id),
        headers={"X-Tenant-Id": "rest_77"},
    )
    assert response.json()["reply"] == SUGGESTION_NOT_VALID_REPLY
    assert len(fake_order.requests) == calls_before
    assert suggestion_rows(engine)[0].status == "shown"


def test_unknown_suggestion_is_not_valid(client: TestClient, fake_order) -> None:
    place(client)
    calls_before = len(fake_order.requests)
    response = client.post(
        CHAT, json=action("m-2", "accept_suggestion", "sg_nope"), headers=HEADERS
    )
    assert response.json()["reply"] == SUGGESTION_NOT_VALID_REPLY
    assert len(fake_order.requests) == calls_before


def test_order_refusal_keeps_suggestion_shown(client: TestClient, engine, fake_order) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    fake_order.unavailable.add("p_44")
    response = client.post(
        CHAT, json=action("m-2", "accept_suggestion", suggestion_id), headers=HEADERS
    )
    assert response.status_code == 200
    assert "موجود نیست" in response.json()["reply"]
    assert response.json()["order"] is None
    assert suggestion_rows(engine)[0].status == "shown"
    assert [e["event_type"] for e in outbox(engine)] == ["SuggestionShown"]
    # the customer can still decline explicitly
    declined = client.post(
        CHAT, json=action("m-3", "decline_suggestion", suggestion_id), headers=HEADERS
    )
    assert declined.json()["reply"] == DECLINED_REPLY


def test_order_not_editable_keeps_suggestion_shown(client: TestClient, engine, fake_order) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    next(iter(fake_order.orders.values()))["status"] = "ACCEPTED"
    response = client.post(
        CHAT, json=action("m-2", "accept_suggestion", suggestion_id), headers=HEADERS
    )
    assert "قابل تغییر نیست" in response.json()["reply"]
    assert suggestion_rows(engine)[0].status == "shown"


def test_order_down_on_accept_is_503_and_suggestion_stays_shown(
    client: TestClient, engine, fake_order
) -> None:
    suggestion_id = place(client)["suggestion"]["suggestion_id"]
    fake_order.respond = lambda request: httpx.Response(503, json={})
    response = client.post(
        CHAT, json=action("m-2", "accept_suggestion", suggestion_id), headers=HEADERS
    )
    assert response.status_code == 503
    assert response.json()["type"].endswith("/upstream-unavailable")
    assert suggestion_rows(engine)[0].status == "shown"
    assert [e["event_type"] for e in outbox(engine)] == ["SuggestionShown"]


def test_declined_product_is_not_offered_again_and_limit_is_two(
    client: TestClient, engine, menu: FakeMenu
) -> None:
    first = place(client, "m-1")
    assert first["suggestion"]["product_id"] == "p_44"
    client.post(
        CHAT,
        json=action("m-2", "decline_suggestion", first["suggestion"]["suggestion_id"]),
        headers=HEADERS,
    )
    # a new order in the same session: p_44 was declined, so the next ranked one is offered
    second = place(client, "m-3")
    assert second["suggestion"]["product_id"] == "p_50"
    assert second["suggestion"]["type"] == "complement"
    assert len(suggestion_rows(engine)) == 2


def test_unavailable_product_is_not_suggested(client: TestClient, menu: FakeMenu) -> None:
    menu.products["p_44"] = MenuProduct("p_44", "سیب‌زمینی سرخ‌کرده", False)
    assert place(client)["suggestion"]["product_id"] == "p_50"


def test_nothing_to_suggest_leaves_plain_reply(client: TestClient, menu: FakeMenu, engine) -> None:
    menu.products.clear()
    body = place(client)
    assert body["suggestion"] is None
    assert body["quick_replies"] == []
    assert suggestion_rows(engine) == []

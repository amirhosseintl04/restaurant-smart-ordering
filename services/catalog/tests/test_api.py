"""HTTP behaviour of the internal endpoints against the migrated, seeded database."""

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine

from catalog_service.api.app import build_app
from catalog_service.infrastructure.models import MenuItemRow
from platform_lib.settings import ServiceSettings

TENANT = {"X-Tenant-Id": "rest_42"}
QUOTE = "/internal/catalog/price-quote"
SNAPSHOT = "/internal/catalog/snapshot"


def quote(client: TestClient, *ids: str, headers: dict | None = None):
    body = {"items": [{"product_id": pid, "qty": 1} for pid in ids]}
    return client.post(QUOTE, json=body, headers=TENANT if headers is None else headers)


# Price quote ------------------------------------------------------------------------------


def test_quote_returns_seeded_prices_with_promotion(client: TestClient) -> None:
    response = quote(client, "p_12", "p_31", "p_44")
    assert response.status_code == 200
    body = response.json()
    assert body["currency"] == "IRT"
    assert body["quoted_at"] == "2026-11-18T10:00:00Z"
    prices = {i["product_id"]: (i["list_price"], i["unit_price"]) for i in body["items"]}
    assert prices == {"p_12": (185000, 185000), "p_31": (40000, 40000), "p_44": (60000, 48000)}
    fries = body["items"][2]
    assert fries["promotion"] == {"promotion_id": "promo_7", "discount": 20}
    assert body["unknown_items"] == []
    assert response.headers["X-Correlation-Id"]


def test_quote_flags_unavailable_item_with_200(client: TestClient, engine: AsyncEngine) -> None:
    async def make_unavailable() -> None:
        async with engine.begin() as connection:
            await connection.execute(
                update(MenuItemRow)
                .where(MenuItemRow.tenant_id == "rest_42", MenuItemRow.product_id == "p_31")
                .values(is_available=False)
            )

    asyncio.run(make_unavailable())
    response = quote(client, "p_31")
    assert response.status_code == 200
    (line,) = response.json()["items"]
    assert line["is_available"] is False
    assert line["unit_price"] == 40000


def test_quote_lists_unknown_items_with_200(client: TestClient) -> None:
    response = quote(client, "p_12", "p_404", "p_12", "p_405")
    assert response.status_code == 200
    body = response.json()
    assert [i["product_id"] for i in body["items"]] == ["p_12"]
    assert body["unknown_items"] == ["p_404", "p_405"]


def test_quote_does_not_see_other_tenant(client: TestClient, other_tenant: str) -> None:
    mine = quote(client, "p_12", "p_99").json()
    assert mine["items"][0]["name"] == "همبرگر مرغ"
    assert mine["items"][0]["unit_price"] == 185000
    assert mine["unknown_items"] == ["p_99"]

    theirs = quote(client, "p_12", "p_31", headers={"X-Tenant-Id": other_tenant}).json()
    assert theirs["items"] == [
        {
            "product_id": "p_12",
            "name": "پیتزا",
            "is_available": False,
            "list_price": 999000,
            "unit_price": 499500,
            "promotion": {"promotion_id": "promo_x", "discount": 50},
        }
    ]
    assert theirs["unknown_items"] == ["p_31"]


def test_quote_without_tenant_is_400(client: TestClient) -> None:
    response = quote(client, "p_12", headers={})
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"].endswith("/tenant-required")


def test_quote_invalid_body_is_422(client: TestClient) -> None:
    cases = [
        ({"items": [{"product_id": "p_12", "qty": 0}]}, "body.items.0.qty"),
        ({"items": []}, "body.items"),
        ({"items": [{"product_id": "bad id", "qty": 1}]}, "body.items.0.product_id"),
        ({"items": [{"product_id": "p_12", "qty": 1, "x": 1}]}, "body.items.0.x"),
        ({"items": [{"product_id": "p_12", "qty": 1}] * 51}, "body.items"),
        ({}, "body.items"),
    ]
    for body, pointer in cases:
        response = client.post(QUOTE, json=body, headers=TENANT)
        assert response.status_code == 422, body
        problem = response.json()
        assert problem["type"].endswith("/validation-error")
        assert pointer in [e["pointer"] for e in problem["errors"]], problem


# Snapshot ---------------------------------------------------------------------------------


def test_snapshot_shape(client: TestClient) -> None:
    response = client.get(SNAPSHOT, headers=TENANT)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"generated_at", "items", "next_cursor"}
    assert body["generated_at"] == "2026-11-18T10:00:00Z"
    assert body["next_cursor"] is None
    by_id = {i["product_id"]: i for i in body["items"]}
    assert len(by_id) == 20
    burger, drink, fries = by_id["p_12"], by_id["p_31"], by_id["p_44"]
    assert set(burger) == {
        "product_id",
        "name",
        "aliases",
        "description",
        "category",
        "price",
        "is_available",
        "active_promotion",
        "complements",
    }
    assert burger["complements"] == [
        {"product_id": "p_44", "priority": 1},
        {"product_id": "p_31", "priority": 2},
    ]
    assert drink["category"] == "نوشیدنی"
    assert drink["aliases"] == ["نوشابه", "نوشابه بزرگ"]
    assert fries["active_promotion"] == {
        "promotion_id": "promo_7",
        "discount": 20,
        "valid_until": "2030-12-31T20:30:00Z",
    }


def test_snapshot_pagination(client: TestClient) -> None:
    seen, cursor, pages = [], None, 0
    while True:
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        body = client.get(SNAPSHOT, headers=TENANT, params=params).json()
        pages += 1
        seen += [i["product_id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 10
    assert seen == sorted(seen) and len(set(seen)) == 20 and seen[:2] == ["p_12", "p_13"]


def test_snapshot_invalid_query_is_422(client: TestClient) -> None:
    for params, pointer in [
        ({"limit": 0}, "query.limit"),
        ({"limit": 501}, "query.limit"),
        ({"cursor": "not-a-cursor"}, "query.cursor"),
    ]:
        response = client.get(SNAPSHOT, headers=TENANT, params=params)
        assert response.status_code == 422, params
        assert pointer in [e["pointer"] for e in response.json()["errors"]]


def test_snapshot_does_not_see_other_tenant(client: TestClient, other_tenant: str) -> None:
    mine = client.get(SNAPSHOT, headers=TENANT).json()
    assert "p_99" not in {i["product_id"] for i in mine["items"]}
    assert mine["items"][0]["name"] == "همبرگر مرغ"

    theirs = client.get(SNAPSHOT, headers={"X-Tenant-Id": other_tenant}).json()
    assert [i["product_id"] for i in theirs["items"]] == ["p_12", "p_99"]
    assert theirs["items"][0]["aliases"] == ["پیتزا بزرگ"]
    assert theirs["items"][0]["complements"] == [{"product_id": "p_99", "priority": 1}]


def test_snapshot_without_tenant_is_400(client: TestClient) -> None:
    assert client.get(SNAPSHOT).status_code == 400


# Health -----------------------------------------------------------------------------------


def test_health(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    not_ready = client.get("/health/ready")
    assert not_ready.status_code == 503
    assert not_ready.json()["checks"] == {"database": "ok", "broker": "failed"}

    client.app.state.broker.connection = SimpleNamespace(is_closed=False)
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok", "checks": {"database": "ok", "broker": "ok"}}
    client.app.state.broker.connection = None


class FakeRelay:
    def __init__(self) -> None:
        self.events: list[str] = []

    def start(self) -> None:
        self.events.append("start")

    async def stop(self) -> None:
        self.events.append("stop")


def test_lifespan_runs_the_outbox_relay(engine) -> None:
    relay = FakeRelay()
    settings = ServiceSettings(service_name="catalog-service", database_url="sqlite://")
    app = build_app(settings, engine=engine, relay=relay, configure_logs=False)
    with TestClient(app):
        assert relay.events == ["start"]
    assert relay.events == ["start", "stop"]
    assert app.state.broker.connection is None  # no RABBITMQ_URL: never connected


def test_relay_is_not_started_without_the_broker(client: TestClient) -> None:
    assert client.app.state.relay.name == "catalog-service-relay"
    assert not client.app.state.relay.running

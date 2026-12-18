"""Fake order end to end (I1-15; SAD 10.1, 6.1, 13.2).

POST /v1/chat/messages through Kong -> Conversation (real pipeline, stub LLM) -> Order -> Catalog,
then the outbox, RabbitMQ, Notification (`would_notify`) and Analytics. Run with
`uv run pytest tests/e2e`. Other e2e tests share the stack, so effects are counted against a
baseline and the outbox is filtered by this test's correlation_id.
"""

import time
import uuid

import httpx
import pytest
from e2e_stack import Stack, read_env_value

TEXT = "دو تا همبر مرغ با یه نوشابه خانواده"
CORRELATION_SERVICES = {
    "conversation": "conversation-svc",
    "order": "order-svc",
    "catalog": "catalog-svc",
    "notification": "notification-svc",
}


def poll(fn, timeout: float = 30.0, interval: float = 1.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    pytest.fail(f"condition not met within {timeout}s; last value: {last!r}")


def order_created_outbox(stack: Stack, correlation_id: str) -> list[list[str]]:
    return stack.psql(
        "order_db",
        "select event_id, correlation_id, (published_at is not null) from outbox "
        f"where event_type = 'OrderCreated' and correlation_id = '{correlation_id}'",
    )


def downstream_state(stack: Stack) -> dict:
    deliveries = stack.psql("notification_db", "select count(*) from deliveries")[0][0]
    counters = stack.psql(
        "analytics_db",
        "select coalesce(sum(count), 0) from event_counters where event_type = 'OrderCreated'",
    )[0][0]
    revenue = stack.psql("analytics_db", "select coalesce(sum(revenue), 0) from daily_sales")[0][0]
    return {"deliveries": int(deliveries), "counter": int(counters), "revenue": int(revenue)}


def _settled(stack: Stack, base: dict) -> dict | None:
    state = downstream_state(stack)
    delta = {k: state[k] - base[k] for k in state}
    return delta if delta["deliveries"] and delta["counter"] else None


def test_fake_order_end_to_end(stack: Stack):
    api_key = read_env_value("GATEWAY_ADAPTER_API_KEY")
    correlation_id = f"c-e2e-{uuid.uuid4()}"
    body = {
        "channel": "bale",
        "external_user_id": "98123456",
        "message_id": f"e2e-{uuid.uuid4()}",
        "text": TEXT,
    }
    headers = {"apikey": api_key, "X-Correlation-Id": correlation_id}
    url = f"{stack.base_url}/v1/chat/messages"
    baseline = downstream_state(stack)
    with httpx.Client(trust_env=False, timeout=15) as client:
        # Step 2: the order through the gateway.
        first = client.post(url, json=body, headers=headers)
        assert first.status_code == 200, first.text
        data = first.json()
        assert first.headers["X-Correlation-Id"] == correlation_id
        items = {i["product_id"]: i["qty"] for i in data["order"]["items"]}
        assert items == {"p_12": 2, "p_31": 1}
        assert data["order"]["total"] == 410000
        assert any("؀" <= ch <= "ۿ" for ch in data["reply"])
        order_id = data["order"]["order_id"]

        # Step 3: outbox published, Notification delivery, Analytics counters.
        outbox = poll(
            lambda: [r for r in order_created_outbox(stack, correlation_id) if r[2] == "t"]
        )
        assert len(outbox) == 1
        assert outbox[0][1] == correlation_id
        state = poll(lambda: _settled(stack, baseline))
        assert state == {"deliveries": 1, "counter": 1, "revenue": 410000}
        poll(lambda: "would_notify" in stack.logs("notification-svc"))

        # Step 4: the same correlation_id in every service log.
        missing = [
            name
            for name, svc in CORRELATION_SERVICES.items()
            if correlation_id not in stack.logs(svc)
        ]
        relay_lines = [
            line
            for line in stack.logs("order-svc").splitlines()
            if "outbox_event_published" in line and correlation_id in line
        ]
        if not relay_lines:
            missing.append("relay (outbox_event_published in order-svc)")
        notify_lines = [
            line
            for line in stack.logs("notification-svc").splitlines()
            if "would_notify" in line and correlation_id in line
        ]
        if not notify_lines:
            missing.append("notification would_notify line")
        assert not missing, f"correlation_id {correlation_id} missing in: {missing}"

        # Step 5: resend the identical request; no duplicate effect.
        second = client.post(url, json=body, headers=headers)
        assert second.status_code == 200, second.text
        assert second.json()["order"]["order_id"] == order_id
        assert second.json()["order"]["total"] == 410000
        time.sleep(5)  # give a wrongly created duplicate time to travel through the system
        assert len(order_created_outbox(stack, correlation_id)) == 1
        assert downstream_state(stack) == {k: baseline[k] + state[k] for k in state}

        # Step 6: gateway rejections are problem+json.
        no_key = client.post(url, json=body, headers={"X-Correlation-Id": correlation_id})
        assert no_key.status_code == 401
        assert no_key.headers["content-type"].startswith("application/problem+json")
        internal = client.get(f"{stack.base_url}/internal/orders", headers=headers)
        assert internal.status_code == 404
        assert internal.headers["content-type"].startswith("application/problem+json")

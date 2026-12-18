"""The demo flow end to end (I2-08; SAD 9.1, 9.4, 10.1, 10.2, 13.2).

Four chat turns through Kong with `LLM_PROVIDER=stub` (no API key): order with a suggestion,
accept the suggestion, a price question and an out-of-scope message. The same steps are run by
`scripts/demo/demo.sh` and `demo.ps1`. Run with `uv run pytest tests/e2e`.
"""

import time
import uuid

import httpx
import pytest
from e2e_stack import Stack, read_env_value

ORDER_TEXT = "دو تا همبر مرغ با یه نوشابه خانواده"
PRICE_TEXT = "سیب زمینی چنده؟"
OUT_OF_SCOPE_TEXT = "هوا چطوره؟"
SERVICES = ("conversation-svc", "order-svc", "catalog-svc", "notification-svc")


def poll(fn, timeout: float = 30.0, interval: float = 1.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    pytest.fail(f"condition not met within {timeout}s; last value: {last!r}")


def has_persian(text: str) -> bool:
    return any("؀" <= ch <= "ۿ" for ch in text)


def test_demo_flow(stack: Stack):
    run = uuid.uuid4().hex[:8]
    correlation_id = f"c-demo-{run}"
    user = f"demo-{run}"
    url = f"{stack.base_url}/v1/chat/messages"
    headers = {"apikey": read_env_value("GATEWAY_ADAPTER_API_KEY")}

    def say(client: httpx.Client, step: str, **fields) -> dict:
        body = {"channel": "bale", "external_user_id": user, "message_id": f"{run}-{step}"}
        response = client.post(
            url,
            json=body | fields,
            headers=headers | {"X-Correlation-Id": f"{correlation_id}-{step}"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert has_persian(data["reply"])
        return data

    with httpx.Client(trust_env=False, timeout=20) as client:
        # 1. The order and one rule-based suggestion.
        first = say(client, "order", text=ORDER_TEXT)
        order = first["order"]
        assert {i["product_id"]: i["qty"] for i in order["items"]} == {"p_12": 2, "p_31": 1}
        assert order["total"] == 410000
        suggestion = first["suggestion"]
        assert suggestion["product_id"] == "p_44"
        assert [r["action_id"] for r in first["quick_replies"]] == [
            "accept_suggestion",
            "decline_suggestion",
        ]

        # 2. Accepting adds the item; the new total comes from Order (promotion price).
        accepted = say(
            client,
            "accept",
            action_id="accept_suggestion",
            suggestion_id=suggestion["suggestion_id"],
        )
        assert accepted["order"]["order_id"] == order["order_id"]
        assert accepted["order"]["total"] == 458000

        # 3. A price question is answered from the menu, without an order.
        price = say(client, "price", text=PRICE_TEXT)
        assert price["order"] is None
        assert "طبق منو" in price["reply"]

        # 4. Out of scope: polite, no order.
        away = say(client, "away", text=OUT_OF_SCOPE_TEXT)
        assert away["order"] is None
        assert away["suggestion"] is None

    # Notification logged the new order, and one correlation_id runs through the services.
    order_correlation = f"{correlation_id}-order"
    poll(
        lambda: any(
            "would_notify" in line and order_correlation in line
            for line in stack.logs("notification-svc").splitlines()
        )
    )
    poll(  # let Analytics settle, so later tests on the shared stack see a stable baseline
        lambda: (
            int(
                stack.psql(
                    "analytics_db",
                    "select coalesce(sum(count), 0) from event_counters "
                    "where event_type = 'OrderCreated'",
                )[0][0]
            )
            >= 1
        )
    )
    missing = [s for s in SERVICES if order_correlation not in stack.logs(s)]
    assert not missing, f"correlation_id {order_correlation} missing in: {missing}"

"""SC-04 style resilience test: Notification down, ordering unaffected (SAD 10.4, QA-A1, QA-R1).

1. `notification-svc` is stopped.
2. An order is placed through Kong: it still succeeds (REST path does not depend on events) and
   Analytics still counts it.
3. The `OrderCreated` event waits in `notification.q` (durable queue, SAD 7.3) and nothing is
   delivered while Notification is down.
4. Notification is started again: exactly one delivery and one `would_notify` line follow, the
   queue drains, and nothing is delivered twice (idempotent consumer, SAD 6.3).
"""

import time
import uuid

import httpx
import pytest
from e2e_stack import Stack, read_env_value

TEXT = "دو تا همبر مرغ با یه نوشابه خانواده"
QUEUE = "notification.q"
ORDER_BUDGET_S = 5.0  # a healthy synchronous order takes well under a second (QA-P1)


def poll(fn, timeout: float = 60.0, interval: float = 1.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    pytest.fail(f"condition not met within {timeout}s; last value: {last!r}")


def queue_state(stack: Stack, queue: str) -> dict[str, int] | None:
    """`messages` (ready + unacknowledged) and `consumers` of a queue, None if undeclared."""
    result = stack.compose(
        "exec",
        "-T",
        "rabbitmq",
        "rabbitmqctl",
        "-q",
        "list_queues",
        "name",
        "messages",
        "consumers",
    )
    assert result.returncode == 0, result.stderr
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == queue:
            return {"messages": int(parts[1]), "consumers": int(parts[2])}
    return None


def deliveries(stack: Stack) -> int:
    return int(stack.psql("notification_db", "select count(*) from deliveries")[0][0])


def counted_orders(stack: Stack) -> int:
    rows = stack.psql(
        "analytics_db",
        "select coalesce(sum(count), 0) from event_counters where event_type = 'OrderCreated'",
    )
    return int(rows[0][0])


def would_notify_lines(stack: Stack, correlation_id: str) -> list[str]:
    return [
        line
        for line in stack.logs("notification-svc").splitlines()
        if "would_notify" in line and correlation_id in line
    ]


def test_notification_down_does_not_affect_ordering_and_event_is_delivered_once(stack: Stack):
    assert queue_state(stack, QUEUE) is not None, "notification.q must be declared at start-up"
    assert poll(lambda: (queue_state(stack, QUEUE) or {}).get("consumers") == 1)
    deliveries_before = deliveries(stack)
    counted_before = counted_orders(stack)

    stopped = stack.compose("stop", "notification-svc")
    assert stopped.returncode == 0, stopped.stderr
    try:
        assert poll(lambda: queue_state(stack, QUEUE) == {"messages": 0, "consumers": 0}), (
            "the queue must outlive its consumer and be empty before the order"
        )

        correlation_id = f"c-sc04-{uuid.uuid4()}"
        body = {
            "channel": "bale",
            "external_user_id": "98123456",
            "message_id": f"sc04-{uuid.uuid4()}",
            "text": TEXT,
        }
        headers = {
            "apikey": read_env_value("GATEWAY_ADAPTER_API_KEY"),
            "X-Correlation-Id": correlation_id,
        }
        with httpx.Client(trust_env=False, timeout=15) as client:
            started = time.monotonic()
            response = client.post(f"{stack.base_url}/v1/chat/messages", json=body, headers=headers)
            elapsed = time.monotonic() - started

        # Ordering is unaffected (QA-A1).
        assert response.status_code == 200, response.text
        assert elapsed < ORDER_BUDGET_S
        order = response.json()["order"]
        assert order["total"] == 410000
        assert {i["product_id"]: i["qty"] for i in order["items"]} == {"p_12": 2, "p_31": 1}

        # The event waits in the durable queue; Analytics is a different consumer and proceeds.
        assert poll(lambda: queue_state(stack, QUEUE) == {"messages": 1, "consumers": 0}), (
            f"OrderCreated must wait in {QUEUE}: {queue_state(stack, QUEUE)}"
        )
        assert poll(lambda: counted_orders(stack) == counted_before + 1)
        assert deliveries(stack) == deliveries_before, "nothing is delivered while it is down"
    finally:
        stack.compose("start", "notification-svc")

    # Back up: exactly one delivery and one `would_notify` line, and the queue drains.
    assert poll(lambda: deliveries(stack) == deliveries_before + 1, timeout=120)
    assert poll(lambda: queue_state(stack, QUEUE) == {"messages": 0, "consumers": 1}, timeout=60)
    assert poll(lambda: len(would_notify_lines(stack, correlation_id)) == 1)
    time.sleep(5)  # a wrong second delivery would arrive within this window
    assert deliveries(stack) == deliveries_before + 1
    assert len(would_notify_lines(stack, correlation_id)) == 1
    assert counted_orders(stack) == counted_before + 1, "Analytics must not recount"

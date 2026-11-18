"""RabbitMQ topology names and declarations against `contracts/events/registry.json` (SAD 7.3)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from platform_lib.topology import (
    CONSUMER_QUEUES,
    DLQ_SUFFIX,
    MAX_RETRY_ATTEMPTS,
    RETRY_DELAYS,
    ROUTING_KEYS,
    broker_check,
    declare_consumer_topology,
    queue_for,
    queue_plan,
    retry_target,
    routing_key_for,
)

REGISTRY = json.loads(
    (Path(__file__).resolve().parents[3] / "contracts" / "events" / "registry.json").read_text(
        encoding="utf-8"
    )
)


def test_exchange_matches_the_registry() -> None:
    assert REGISTRY["exchange"] == {"name": "domain.events", "type": "topic", "durable": True}


def test_queues_and_bindings_match_the_registry() -> None:
    expected = {(q["name"], q["consumer"], tuple(q["bindings"])) for q in REGISTRY["queues"]}
    assert {(q.name, q.consumer, q.bindings) for q in CONSUMER_QUEUES} == expected


def test_retry_queues_dlq_and_attempts_match_the_registry() -> None:
    retry = REGISTRY["retry"]
    assert [(d.suffix, d.ttl_ms) for d in RETRY_DELAYS] == [
        (q["suffix"], q["ttl_ms"]) for q in retry["queues"]
    ]
    assert DLQ_SUFFIX == retry["dlq_suffix"]
    assert MAX_RETRY_ATTEMPTS == retry["max_attempts"]


def test_routing_keys_match_the_registry() -> None:
    assert ROUTING_KEYS == {e["event_type"]: e["routing_key"] for e in REGISTRY["events"]}
    assert routing_key_for("OrderCreated") == "order.created"
    with pytest.raises(KeyError):
        routing_key_for("CreateOrder")


def test_queue_for_service() -> None:
    assert queue_for("notification-service").name == "notification.q"
    with pytest.raises(KeyError):
        queue_for("identity-service")  # publishes only


def test_plan_for_analytics() -> None:
    plan = {d.name: d for d in queue_plan(queue_for("analytics-service"))}
    assert list(plan) == [
        "analytics.q",
        "analytics.q.retry.10s",
        "analytics.q.retry.1m",
        "analytics.q.retry.5m",
        "analytics.q.dlq",
    ]
    main = plan["analytics.q"]
    assert main.bindings == ("order.*", "suggestion.*", "customer.*")
    assert main.arguments["x-dead-letter-routing-key"] == "analytics.q.dlq"
    retry = plan["analytics.q.retry.1m"]
    assert retry.bindings == ()
    assert retry.arguments == {
        "x-message-ttl": 60_000,
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": "analytics.q",
    }
    assert plan["analytics.q.dlq"].arguments == {}


def test_retry_target_walks_the_delays_then_the_dlq() -> None:
    targets = [retry_target("order.q", n) for n in range(5)]
    assert targets == [
        "order.q.retry.10s",
        "order.q.retry.1m",
        "order.q.retry.5m",
        "order.q.dlq",
        "order.q.dlq",
    ]
    with pytest.raises(ValueError):
        retry_target("order.q", -1)


class FakeQueue:
    def __init__(self, name: str, log: list) -> None:
        self.name = name
        self.log = log

    async def bind(self, exchange: Any, routing_key: str) -> None:
        self.log.append(("bind", self.name, exchange.name, routing_key))


class FakeExchange:
    def __init__(self, name: str) -> None:
        self.name = name


class FakeChannel:
    def __init__(self) -> None:
        self.log: list = []

    async def declare_exchange(self, name: str, type: Any, durable: bool) -> FakeExchange:  # noqa: A002
        self.log.append(("exchange", name, str(type.value), durable))
        return FakeExchange(name)

    async def declare_queue(self, name: str, durable: bool, arguments: dict) -> FakeQueue:
        self.log.append(("queue", name, durable, arguments))
        return FakeQueue(name, self.log)


def test_declaration_against_a_fake_channel() -> None:
    channel = FakeChannel()
    asyncio.run(declare_consumer_topology(channel, queue_for("notification-service")))  # type: ignore[arg-type]
    assert channel.log[0] == ("exchange", "domain.events", "topic", True)
    queues = [entry for entry in channel.log if entry[0] == "queue"]
    assert [q[1] for q in queues] == [
        "notification.q",
        "notification.q.retry.10s",
        "notification.q.retry.1m",
        "notification.q.retry.5m",
        "notification.q.dlq",
    ]
    assert all(q[2] is True for q in queues)
    binds = [entry for entry in channel.log if entry[0] == "bind"]
    assert binds == [("bind", "notification.q", "domain.events", "order.*")]


def test_broker_check() -> None:
    class Connection:
        is_closed = False

    assert asyncio.run(broker_check(lambda: Connection())())  # type: ignore[arg-type,return-value]
    assert not asyncio.run(broker_check(lambda: None)())


def test_plan_accepts_short_test_delays_but_not_other_suffixes() -> None:
    from platform_lib.topology import RetryDelay

    short = tuple(RetryDelay(d.suffix, 100) for d in RETRY_DELAYS)
    plan = queue_plan(queue_for("order-service"), short)
    assert [d.arguments.get("x-message-ttl") for d in plan[1:4]] == [100, 100, 100]
    with pytest.raises(ValueError):
        queue_plan(queue_for("order-service"), (RetryDelay(".retry.1s", 1000),))

"""Health endpoints and the background consumer lifecycle (SAD 13.2)."""

import asyncio

from fastapi.testclient import TestClient

from analytics_service.infrastructure.broker import BackgroundConsumer


def test_health_live(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Correlation-Id"]


def test_health_ready_reports_missing_broker(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "broker": "failed"},
    }


def test_health_needs_no_tenant(client: TestClient) -> None:
    assert client.get("/health/live", headers={}).status_code == 200


def test_consumer_not_started_without_broker(client: TestClient) -> None:
    assert client.app.state.consumer.running is False


def test_background_consumer_restarts_after_failure_and_stops_cleanly() -> None:
    attempts: list[int] = []
    stopped = asyncio.Event()

    async def run(stop: asyncio.Event) -> None:
        attempts.append(len(attempts))
        if len(attempts) < 3:
            raise ConnectionError("broker down")
        await stop.wait()
        stopped.set()

    async def main() -> None:
        consumer = BackgroundConsumer(run, initial_backoff_s=0.01, max_backoff_s=0.02)
        consumer.start()
        for _ in range(200):
            if len(attempts) == 3:
                break
            await asyncio.sleep(0.01)
        assert consumer.running
        await consumer.stop()
        assert not consumer.running

    asyncio.run(main())
    assert len(attempts) == 3
    assert stopped.is_set()


def test_background_consumer_stop_times_out_on_a_stuck_runner() -> None:
    async def run(stop: asyncio.Event) -> None:
        await asyncio.sleep(3600)

    async def main() -> None:
        consumer = BackgroundConsumer(run, stop_timeout_s=0.05)
        consumer.start()
        await asyncio.sleep(0)
        await consumer.stop()
        assert not consumer.running

    asyncio.run(main())


def test_stop_without_start_is_a_no_op() -> None:
    asyncio.run(BackgroundConsumer(lambda stop: stop.wait()).stop())

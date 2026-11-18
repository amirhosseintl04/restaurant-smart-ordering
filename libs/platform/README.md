# platform-lib

Shared **technical** code for every service (package `platform_lib`, SAD 12.4, ADR-14). No
domain model lives here (CLAUDE.md rule 3); the lint configuration in `pyproject.toml` bans
imports of any service or adapter package.

| Module | Content | SAD / ADR |
| --- | --- | --- |
| `settings` | `ServiceSettings`: generic environment variables and the DB pool budget | 12.3, F1-10 |
| `logs` | `configure_logging`, `get_logger`: structlog JSON lines | 13.2 |
| `context` | Correlation, tenant and event IDs in context variables, mirrored into logs | 8.2, 13.2 |
| `middleware` | `RequestContextMiddleware`: `X-Correlation-Id`, required `X-Tenant-Id`, last-resort 500 | 8.2, 11.1 |
| `problems` | `ProblemType`, `ProblemError`, RFC 9457 handlers | 11.1, 11.5 |
| `health` | `/health/live`, `/health/ready` with pluggable checks | 13.2 |
| `app` | `create_app` and the `tenant_id` / `correlation_id` dependencies | 11.1 |
| `http_client` | `internal_client`, `propagation_headers` for internal calls | 6.1, 8.2 |
| `envelope` | `EventEnvelope`, `parse_envelope` | 7.1, 7.4 |
| `topology` | Exchange, consumer queues, retry queues, DLQ; `declare_consumer_topology` | 7.3 |
| `db` | Async engine with the pool budget, `database_check` | 8.1, F1-10 |
| `outbox` | `OutboxMixin`, `ProcessedEventMixin`, `add_to_outbox`, `process_once` | 6.3, ADR-10 |
| `relay` | Outbox relay process: `python -m platform_lib.relay` | 6.3, ADR-10, I1-05 |
| `consumer` | `run_consumer`: process once, retry queues, DLQ | 6.3, 7.3, 10.4, F1-16 |
| `lifecycle` | Graceful shutdown on SIGTERM / SIGINT for the worker processes | 13.2 |

## Environment variables

Read by `ServiceSettings` from the environment only (no `.env` file is opened). Empty values
count as unset, because Compose renders an unset `${VAR}` as an empty string.

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `SERVICE_NAME` | yes | | Service name, e.g. `order-service`; also the event `producer` |
| `DATABASE_URL` | for DB use | | Own database; `postgresql://` is switched to the asyncpg driver |
| `RABBITMQ_URL` | for broker use | | AMQP URL |
| `EVENTS_EXCHANGE` | no | `domain.events` | Topic exchange (SAD 7.3) |
| `ENVIRONMENT` | no | `development` | Environment name (SAD 12.3) |
| `LOG_LEVEL` | no | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `DB_POOL_SIZE` | no | `3` | Persistent connections per process (1 to 20) |
| `DB_MAX_OVERFLOW` | no | `2` | Extra connections under load (0 to 20) |
| `DB_POOL_TIMEOUT` | no | `5` | Seconds to wait for a free connection |
| `OUTBOX_POLL_INTERVAL` | no | `1` | Relay: seconds between polls when the last batch was not full (0 < x <= 60) |
| `OUTBOX_BATCH_SIZE` | no | `100` | Relay: rows locked and published per transaction (1 to 1000) |
| `CONSUMER_PREFETCH` | no | `10` | Consumer: unacknowledged messages delivered at once (1 to 1000) |

Pool budget (F1-10): an API process opens at most `DB_POOL_SIZE + DB_MAX_OVERFLOW` = 5
connections. The worker processes handle one transaction at a time and use one connection
each: the relay creates its engine with `pool_size=1, max_overflow=0`, and a consumer entry
module should do the same. Seven API processes (35), five relays (5) and five consumers (5)
use at most 45 of PostgreSQL's 100 `max_connections`, leaving room for migrations and
administration.

## Use in a service

```python
from platform_lib.app import create_app
from platform_lib.db import create_engine, database_check
from platform_lib.settings import get_settings
from platform_lib.topology import broker_check

settings = get_settings()
engine = create_engine(settings)
connection = None  # aio-pika robust connection, opened in the lifespan

app = create_app(
    settings,
    readiness_checks={
        "database": database_check(engine),
        "broker": broker_check(lambda: connection),
    },
)
```

Raise contract errors with `raise ProblemError(ProblemType.ITEM_UNAVAILABLE, detail=...,
unavailable_items=[...])`. Consume events with `process_once(sessions, ProcessedEvent,
envelope, handler)` so a redelivery has no second effect.

## Outbox relay (publishing services)

Identity, Restaurant, Catalog, Conversation and Order run one relay process beside the API
process, from the same image, with the same `SERVICE_NAME`, `DATABASE_URL` and `RABBITMQ_URL`:

```bash
python -m platform_lib.relay
```

Each poll locks up to `OUTBOX_BATCH_SIZE` unpublished `outbox` rows oldest first with
`FOR UPDATE SKIP LOCKED` (two relay processes never publish the same row), publishes each
envelope to `domain.events` with its routing key as a persistent message, waits for the
publisher confirm and sets `published_at` in the same transaction. A failed publish keeps the
row (with `attempts` and `last_error`) and retries after a doubling back-off capped at 30 s;
the connection reconnects after a broker restart. On start the relay declares the consumer
queues of SAD 7.3 (idempotent), so an event is never unroutable before its consumer first
runs. Delivery is at least once: a crash between the confirm and the commit republishes the
row, and consumers drop the duplicate. SIGTERM finishes the current batch and exits. Log
lines carry `event_id`, `correlation_id` and `tenant_id`.

The relay maps the `outbox` table itself (`RelayOutbox`), so the service only has to create
the table from `OutboxMixin` in its Alembic migration. The Compose block for the relay
process is a Lead change (backlog F1-09).

## Consumer runner (consuming services)

Catalog, Conversation, Order, Notification and Analytics run one consumer process. The
service writes a small entry module and starts it with `python -m <name>_service.consumer`:

```python
import asyncio

from platform_lib.consumer import run_consumer
from platform_lib.db import create_engine, session_factory
from platform_lib.logs import configure_logging
from platform_lib.settings import get_settings

from notification_service.infrastructure.models import ProcessedEvent
from notification_service.application.handlers import on_order_created, on_order_cancelled


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.service_name, settings.log_level)
    engine = create_engine(settings, pool_size=1, max_overflow=0)  # one message at a time
    try:
        await run_consumer(
            settings,
            session_factory(engine),
            ProcessedEvent,
            handlers={"OrderCreated": on_order_created, "OrderCancelled": on_order_cancelled},
            install_signal_handlers=True,
        )
    finally:
        await engine.dispose()


asyncio.run(main())
```

A handler is `async def handler(session: AsyncSession, envelope: EventEnvelope) -> None`. It
runs inside `process_once`: its changes and the `processed_events` row commit together, so a
duplicate delivery has no second effect. It must not commit itself.

Per message the runner (consuming `<service>.q`, one message at a time, `CONSUMER_PREFETCH`
unacked):

- invalid envelope (SAD 7.1): published to `<q>.dlq` with confirms, then acked;
- event type without a handler: acked and logged as `event_ignored`;
- handler success or duplicate: acked;
- handler failure: the same message is published with confirms to `retry_target(queue,
  retries_done)` with `x-retry-count` incremented and `x-last-error`, and only then the
  original is acked (F1-17). The three delay queues (10 s, 1 min, 5 min) dead-letter back to
  `<q>` when the TTL expires; the failure after the third retry goes to `<q>.dlq`
  (ADR-16: `max_attempts: 3`). If that republish fails, the original is nacked with requeue.

`correlation_id`, `tenant_id` and `event_id` are bound to every log line of a message.
SIGTERM cancels the consumer, lets the message in progress finish (up to 30 s) and closes the
connection, which returns any other unacked message to the queue.

## Integration tests

`tests/test_broker_integration.py` runs against a real PostgreSQL and RabbitMQ and is skipped
when they are unreachable. It uses throw-away databases, exchanges and queues (short TTLs
only in its own topology) and restarts the RabbitMQ container once:

```bash
docker compose --env-file .env.example -f deploy/docker-compose.yml   -f deploy/docker-compose.dev.yml -p i105-verify up -d postgres rabbitmq
uv run pytest libs/platform/tests/test_broker_integration.py
docker compose --env-file .env.example -f deploy/docker-compose.yml   -f deploy/docker-compose.dev.yml -p i105-verify down -v
```

Overrides: `PLATFORM_IT_DATABASE_URL` (superuser URL), `PLATFORM_IT_RABBITMQ_URL`,
`PLATFORM_IT_RABBITMQ_CONTAINER` (default `i105-verify-rabbitmq-1`).

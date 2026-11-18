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
| `relay` | Outbox relay `run_relay` (also `python -m platform_lib.relay`) | 6.3, ADR-10, I1-05 |
| `consumer` | `run_consumer`: process once, retry queues, DLQ | 6.3, 7.3, 10.4, F1-16 |
| `background` | `BrokerConnection`, `consumer_supervisor`, `relay_supervisor`, `background_lifespan` | 6.3, 13.2, F1-29 |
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

Pool budget (F1-10): an API pool opens at most `DB_POOL_SIZE + DB_MAX_OVERFLOW` = 5
connections. The relay and the consumer run one transaction at a time inside the same web
process and each uses its own one-connection engine (`create_worker_engine`:
`pool_size=1, max_overflow=0`), never the API pool. Seven API pools (35), five relays (5) and
five consumers (5) use at most 45 of PostgreSQL's 100 `max_connections`, leaving room for
migrations and administration; a service that both publishes and consumes holds 7.

## Use in a service

```python
from platform_lib.app import create_app
from platform_lib.background import BrokerConnection
from platform_lib.db import create_engine, database_check
from platform_lib.settings import get_settings

settings = get_settings()
engine = create_engine(settings)
broker = BrokerConnection(settings.rabbitmq_url)  # started in the lifespan, see below

app = create_app(
    settings,
    readiness_checks={"database": database_check(engine), "broker": broker.check()},
)
```

Raise contract errors with `raise ProblemError(ProblemType.ITEM_UNAVAILABLE, detail=...,
unavailable_items=[...])`. Consume events with `process_once(sessions, ProcessedEvent,
envelope, handler)` so a redelivery has no second effect.

## Background work in the web process (F1-29)

Each Compose block runs only uvicorn, so a service runs its relay and its consumer as
supervised asyncio tasks of its app lifespan (`platform_lib.background`); no extra process or
Compose block is needed:

- `BrokerConnection(settings.rabbitmq_url)`: the readiness connection. The first connect runs
  in the background with a doubling backoff (1 s to 30 s), so `/health/live` answers at once
  and `/health/ready` reports `broker: failed` until it is open. `broker.check()` is the
  readiness check.
- `relay_supervisor(settings)` and `consumer_supervisor(settings, sessions, ProcessedEvent,
  handlers)`: a `Supervisor` that runs `run_relay` / `run_consumer`, restarts it after a
  failure (e.g. broker or database down) with the same backoff, and on stop sets its stop
  event, waits for the batch or message in progress (up to 35 s) and only then cancels it.
  Without `RABBITMQ_URL` (or `DATABASE_URL` for the relay) the supervisor logs
  `background_task_disabled` and never starts.
- `background_lifespan(*components, dispose=[engines])`: starts the components in order; on
  shutdown stops them in reverse order and disposes the engines.

A publishing service (Identity, Restaurant, Catalog, Conversation, Order):

```python
settings = get_settings()
engine = create_engine(settings)                 # API pool
broker = BrokerConnection(settings.rabbitmq_url)
relay = relay_supervisor(settings)               # opens its own one-connection engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    async with background_lifespan(broker, relay, dispose=[engine]):
        yield


app = create_app(
    settings,
    lifespan=lifespan,
    readiness_checks={"database": database_check(engine), "broker": broker.check()},
)
```

A consuming service (Notification, Analytics; later Catalog, Conversation, Order) passes the
sessions of a worker engine, never the API engine:

```python
consumer_engine = create_worker_engine(settings)  # one message at a time: one connection
consumer = consumer_supervisor(
    settings,
    session_factory(consumer_engine),
    ProcessedEvent,
    handlers={"OrderCreated": on_order_created, "OrderCancelled": on_order_cancelled},
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    async with background_lifespan(broker, consumer, dispose=[engine, consumer_engine]):
        yield
```

A service that does both lists `broker, relay, consumer`. Tests pass a fake runner
(`runner=...`) or a fake component with `start()` and `async stop()`.

## Outbox relay

Each poll locks up to `OUTBOX_BATCH_SIZE` unpublished `outbox` rows oldest first with
`FOR UPDATE SKIP LOCKED` (two relays never publish the same row), publishes each envelope to
`domain.events` with its routing key as a persistent message, waits for the publisher confirm
and sets `published_at` in the same transaction. A failed publish keeps the row (with
`attempts` and `last_error`) and retries after a doubling back-off capped at 30 s; the
connection reconnects after a broker restart. On start the relay declares the consumer queues
of SAD 7.3 (idempotent), so an event is never unroutable before its consumer first runs.
Delivery is at least once: a crash between the confirm and the commit republishes the row,
and consumers drop the duplicate. Stopping finishes the current batch. Log lines carry
`event_id`, `correlation_id` and `tenant_id`.

The relay maps the `outbox` table itself (`RelayOutbox`), so the service only has to create
the table from `OutboxMixin` in its Alembic migration. `python -m platform_lib.relay` still
runs it as a standalone process (SIGTERM-aware) if a deployment ever needs one.

## Consumer runner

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
Stopping cancels the consumer, lets the message in progress finish (up to 30 s) and closes the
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

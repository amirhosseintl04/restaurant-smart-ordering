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

The outbox relay (publishing with confirms) is backlog I1-05.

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

Pool budget (F1-10): one process opens at most `DB_POOL_SIZE + DB_MAX_OVERFLOW` = 5
connections. Seven services, each with an API process and an outbox relay process, use at most
70 of PostgreSQL's 100 `max_connections`, leaving room for migrations and administration.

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

## Retries

A consumer that fails republishes the message to `retry_target(queue, retries_done)` (header
`x-retry-count`) and acks the original: 10 s, 1 min and 5 min delay queues, then the DLQ. The
delay queues dead-letter back to the main queue when the TTL expires.

# Notification service

Delivers messages to staff and customers (SAD 4.2). Database `notification_db`.

Layout and import rules: [service template](../README.md). Contract:
[`contracts/openapi/notification.yaml`](../../contracts/openapi/notification.yaml); events:
[`contracts/events/registry.json`](../../contracts/events/registry.json).

## Endpoints

Health endpoints only; the service is event driven.

Every service also answers `GET /health/live` and `GET /health/ready` (database and broker checked).

## Events

Consumes `order.*` from `notification.q`: `OrderCreated`, `OrderUpdated` (sent to staff, SAD 10.2), `OrderStatusChanged` and `OrderCancelled` become notices. In Iteration 1 delivery is the log line `would_notify` with the `correlation_id`. A failed message is republished to its retry queue, then the DLQ (ADR-17). Publishes nothing.

## Data owned

`deliveries`, `processed_events` (SAD 8.1). A duplicate event writes no second log line.

## Tests

```bash
uv run pytest services/notification
```

## Iteration 1 scope

Logging stub, no Bale delivery. Deferred: templates, Bale delivery to staff and customers (Iteration 3). The end-to-end test asserts the `would_notify` line, see [`tests/e2e`](../../tests/e2e/README.md).

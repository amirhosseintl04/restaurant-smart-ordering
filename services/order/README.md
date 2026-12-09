# Order service

Order lifecycle: creation with a price snapshot, item edits, status machine (SAD 4.2, 6.4, 10.5). Database `order_db`.

Layout and import rules: [service template](../README.md). Contract:
[`contracts/openapi/order.yaml`](../../contracts/openapi/order.yaml); events:
[`contracts/events/registry.json`](../../contracts/events/registry.json).

## Endpoints

- `POST /internal/orders`: create an order; requires `Idempotency-Key` and `X-Tenant-Id`; quotes Catalog and snapshots prices in `order_items`.
- `GET /internal/orders/{order_id}` and `PATCH /internal/orders/{order_id}/items`: read and edit items (Conversation to Order).
- `GET /v1/orders`: staff queue filtered by status, oldest first.

Every service also answers `GET /health/live` and `GET /health/ready` (database and broker checked).

## Events

Publishes `OrderCreated`, `OrderUpdated`, `OrderStatusChanged` and `OrderCancelled` through the outbox. Consumes `restaurant.registered` and `restaurant.suspended` from `order.q` to track tenant status.

## Data owned

`orders`, `order_items`, `order_status_history`, `idempotency_keys`, `tenant_status`, `outbox`, `processed_events` (SAD 8.1).

## Tests

```bash
uv run pytest services/order
```

## Iteration 1 scope

Creation, idempotent replay, price snapshot and the status machine as domain rules. A tenant never seen counts as active, because no registration flow exists yet. Deferred: staff status transitions and cancel over HTTP, full Iteration 2 validation, Row-Level Security (F1-30).

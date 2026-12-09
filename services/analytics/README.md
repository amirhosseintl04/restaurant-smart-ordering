# Analytics service

Aggregated reporting data built from events, with no personal data (SAD 4.2). Database `analytics_db`.

Layout and import rules: [service template](../README.md). Contract:
[`contracts/openapi/analytics.yaml`](../../contracts/openapi/analytics.yaml); events:
[`contracts/events/registry.json`](../../contracts/events/registry.json).

## Endpoints

Health endpoints only; report endpoints are not part of Iteration 1.

Every service also answers `GET /health/live` and `GET /health/ready` (database and broker checked).

## Events

Consumes `order.*`, `suggestion.*` and `customer.*` from `analytics.q`. Publishes nothing.

## Data owned

`event_counters` (one counter per tenant, UTC day and event type), `daily_sales`, `processed_events`. `suggestion_stats` follows with the suggestion events (F1-35).

## Tests

```bash
uv run pytest services/analytics
```

## Iteration 1 scope

Idempotent counters and daily sales. Revenue counts only `OrderCreated.total`, so edits and cancellations are ignored (F1-34); days are bucketed by UTC (F1-33). Deferred: `/v1/reports/*` (Iteration 4).

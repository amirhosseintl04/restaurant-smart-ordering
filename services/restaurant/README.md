# Restaurant service

Tenant registry: restaurants, subscription state and suspension (SAD 4.2). Database `restaurant_db`. A restaurant's `id` is its tenant id (ADR-16).

Layout and import rules: [service template](../README.md). Contract:
[`contracts/openapi/restaurant.yaml`](../../contracts/openapi/restaurant.yaml); events:
[`contracts/events/registry.json`](../../contracts/events/registry.json).

## Endpoints

Health endpoints only; the admin endpoints are not part of Iteration 1.

Every service also answers `GET /health/live` and `GET /health/ready` (database and broker checked).

## Events

Publishes `RestaurantRegistered` and `RestaurantSuspended` through the outbox; Catalog and Order consume them. The `register_restaurant` use case exists and is unit tested but is not exposed over HTTP. Consumes nothing.

## Data owned

`restaurants`, `outbox` (SAD 8.1). No separate `tenant_id` column (ADR-16).

## Tests

```bash
uv run pytest services/restaurant
```

## Iteration 1 scope

Skeleton, domain rules and the registration use case. Deferred: `/v1/admin/*` endpoints (F1-24), a reactivation event (D1-03), binding the event's `correlation_id` in the registration log (F1-28).

# Identity service

Customer identity per channel and, later, staff authentication and API keys (SAD 4.2). Database `identity_db`.

Layout and import rules: [service template](../README.md). Contract:
[`contracts/openapi/identity.yaml`](../../contracts/openapi/identity.yaml); events:
[`contracts/events/registry.json`](../../contracts/events/registry.json).

## Endpoints

- `GET /internal/customers/by-channel`: look up a customer by channel and external user ID (Conversation to Identity, SAD 11.3).

Every service also answers `GET /health/live` and `GET /health/ready` (database and broker checked).

## Events

Will publish `CustomerRegistered` (`customer.registered`) through the outbox (table present, no code path yet). Consumes nothing.

## Data owned

`customers`, `channel_identities`, `outbox` (SAD 8.1). Only key hashes will be stored.

## Tests

```bash
uv run pytest services/identity
```

## Iteration 1 scope

Skeleton with the by-channel lookup. Deferred: login and token issuing (F1-23, F1-25), API keys, member registration that publishes `CustomerRegistered` (D1-02).

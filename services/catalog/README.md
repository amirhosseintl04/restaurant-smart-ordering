# Catalog service

Source of truth for menu, prices, availability, promotions and complement rules (SAD 4.2, 6.4). Database `catalog_db`.

Layout and import rules: [service template](../README.md). Contract:
[`contracts/openapi/catalog.yaml`](../../contracts/openapi/catalog.yaml); events:
[`contracts/events/registry.json`](../../contracts/events/registry.json).

## Endpoints

- `POST /internal/catalog/price-quote`: prices and availability for a list of products; always 200, unknown or unavailable items are flagged (Order to Catalog).
- `GET /internal/catalog/snapshot`: full menu for rebuilding the Conversation read model (SAD 8.3).

Every service also answers `GET /health/live` and `GET /health/ready` (database and broker checked).

## Events

Will publish `MenuItemUpdated`, `MenuItemAvailabilityChanged`, `PromotionActivated`, `PromotionExpired` and consume `restaurant.*` from `catalog.q`; neither is wired yet (the `outbox` and `processed_events` tables exist).

## Data owned

`categories`, `menu_items`, `item_aliases`, `promotions`, `complement_rules`, `outbox`, `processed_events` (SAD 8.1).

## Tests

```bash
uv run pytest services/catalog
```

## Iteration 1 scope

Read side only, from seed data. Migration `0002` seeds the `rest_42` demo menu in every environment (F1-31). Deferred: menu writes and events, promotions, Row-Level Security (F1-30).

# Conversation service

Chat orchestration: sessions, messages and, later, the AI core and suggestion engine (SAD 4.2, 9). Database `conversation_db` (pgvector enabled).

Layout and import rules: [service template](../README.md). Contract:
[`contracts/openapi/conversation.yaml`](../../contracts/openapi/conversation.yaml); events:
[`contracts/events/registry.json`](../../contracts/events/registry.json).

## Endpoints

- `POST /v1/chat/messages`: customer message or button action from a channel adapter. In Iteration 1 it is a stub: whatever the text, it places one fixed fake order through Order (after an Identity lookup) and returns the confirmation.

Every service also answers `GET /health/live` and `GET /health/ready` (database and broker checked).

## Events

Will publish `SuggestionShown`, `SuggestionAccepted`, `SuggestionDeclined` and consume `catalog.*` from `conversation.q`; neither is wired yet (the `outbox` and `processed_events` tables exist).

## Data owned

`sessions`, `messages`, `outbox`, `processed_events` (SAD 8.1); `menu_projection` arrives in Iteration 2.

## Tests

```bash
uv run pytest services/conversation
```

## Iteration 1 scope

Stub chat endpoint without an LLM or retrieval. The `Idempotency-Key` towards Order is `<channel>:<external_user_id>:<message_id>`, sent as `sha256:<hex>` past 255 characters (ADR-16). Deferred: extraction, retrieval, suggestions, the menu projection and the snapshot rebuild call to Catalog (Iteration 2).

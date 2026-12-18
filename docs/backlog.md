# Backlog

Iterations follow SAD section 17.1 (XP: short iterations, the first iteration builds the whole
architecture as a working skeleton). Task IDs are `I<iteration>-<nn>`. Owners are the roles in
`CLAUDE.md`. Every task is one delegation and one branch. The human approves each iteration
plan, every merge to `main`, and any contract or architecture change.

| Iteration | Week | Goal | Demonstrable output |
| --- | --- | --- | --- |
| 0 — Exploration | 1 | Bootstrap, extraction prototype on 50 sample messages, finalize SAD | Repo skeleton, initial accuracy report, LLM decision (ADR-13) |
| 1 — Architecture skeleton | 2–3 | Seven services, gateway, RabbitMQ, outbox, health checks, Docker Compose, CI | One fake order end to end, from the gateway to the notification |
| 2 — Ordering core | 4–5 | Hybrid retrieval, real extraction, validation in Order, Bale adapter | Real order in the Bale bot; first QA-AI1 measurement |
| 3 — Suggestions and notifications | 6–7 | Suggestion engine, button acceptance, Notification, staff status flow | Scenarios 1 and 2 of SAD section 10 fully working |
| 4 — Reporting and hardening | 8 | Analytics, demo web chat, load and failure tests | Release 1.0 |

Status legend: `[ ]` open, `[~]` in progress, `[x]` done.

---

## Iteration 0 — Exploration

| ID | Task | Owner | Depends on | Acceptance criteria | Status |
| --- | --- | --- | --- | --- | --- |
| I0-01 | Bootstrap project structure and agent workflow (SAD moved, CLAUDE.md, ADR log, backlog, agents, settings, hook, root files) | Lead | — | All files exist, settings JSON valid, one commit `chore: bootstrap project structure and agent workflow` | [x] |
| I0-02 | Golden set: 50 labeled colloquial Persian order messages (intent, items, quantities). Draft for correction in `docs/ai/golden-set-v0.md`; converted to `docs/ai/golden-set-v0.jsonl` after the author's corrections | Human + Lead | — | 50+ rows, schema matches SAD 9.3 output, covers all intents of SAD 9.2, Persian digits and typos included | [~] |
| I0-03 | Extraction prototype script (retrieval candidates + structured LLM call) and accuracy report | Lead (fable, high) | I0-02 | Exact-match accuracy reported on the golden set; zero off-menu product IDs; latency per call logged | [ ] |
| I0-04 | LLM provider and model decision recorded as ADR-13 | Human + Lead | I0-03 | ADR-13 Accepted in `docs/decisions.md` and SAD section 14 | [ ] |

## Iteration 1 — Architecture skeleton

Goal: every service runs in Docker Compose with health checks, the outbox relay publishes to
RabbitMQ, Kong routes public traffic, CI runs per service, and one fake order flows from the
gateway to a logged notification (SAD 17.1).

Parallelism: I1-01 is merged first. Then I1-14 (CI) starts immediately, in parallel with the
Lead writing the I1-02 contracts. I1-04 (Docker Compose) also depends only on I1-01 but starts
only after the human confirms Docker Desktop is installed. I1-02 is the gate for everything
else: after it is merged to `main`, tasks marked **P** can run in parallel in separate
implementer worktrees; the seven service skeletons are independent of each other.

| ID | Task | Owner | Depends on | Acceptance criteria | P | Status |
| --- | --- | --- | --- | --- | --- | --- |
| I1-01 | Repo skeleton: uv workspace honoring `.python-version` 3.12 (ADR-12), root `pyproject.toml` with ruff and pytest config, folders from SAD 12.4, service template README | implementer | — | `uv sync` succeeds; `uv run ruff check` on the member folders (`libs services adapters`) is clean; `uv run pytest` passes; layout matches SAD 12.4 (src layout, ADR-14). Done: merged `bb36b00`, 16 tests | — | [x] |
| I1-02 | Contracts: event envelope JSON Schema and one schema per event of SAD 7.2 (14 events) in `contracts/events/`; OpenAPI 3.1 per service in `contracts/openapi/` covering `/health/*`, the internal endpoints of SAD 11.3 and the public endpoints needed for the fake order (`POST /v1/chat/messages`, `GET /v1/orders`) | Lead writes, reviewer validates | I1-01 | Schemas validate against the SAD 7.1 example; `event_version` present; OpenAPI files lint clean; human approves. Committed `a79f286`, `cfefb76`; all 45 decisions approved 2026-11-14 (ADR-16) Done: reviewed and merged (`77e1b9f`, ADR-16 `f890c9c`), fixes `3ee4f0a` | gate | [x] |
| I1-03 | `libs/platform`: settings loader, structlog JSON logging with `correlation_id`, `tenant_id`, `event_id`; FastAPI app factory with `/health/live` and `/health/ready`; correlation and tenant middleware (accept `X-Tenant-Id` only from gateway); RFC 9457 error handler; event envelope model; `outbox` and `processed_events` SQLAlchemy mixins; idempotent consumer helper; RabbitMQ topology declaration (exchange, per-consumer queues, retry queues, DLQ per SAD 7.3); import-boundary lint so no member imports another service's package (F1-03) | implementer | I1-02 | Unit tests for envelope validation, middleware, idempotency helper and topology names; no domain model inside; a stray cross-service import fails the lint Done: merged `a7c822c`, 288 tests | P | [x] |
| I1-04 | `deploy/docker-compose.yml`: PostgreSQL 16 with pgvector image and init script creating seven databases and users (SAD 8.1), RabbitMQ 3.13 with management plugin, Kong DB-less mounted from `gateway/kong.yml` (minimal placeholder with `_format_version` only, replaced by I1-13), volumes `pg-data`, `mq-data`; the seven service blocks pre-declared behind a `services` profile so skeleton tasks never edit the compose file; `.env.example` kept in sync | implementer | I1-01, Docker Desktop confirmed by the human (2026-11-13) | `docker compose config` validates; init script is idempotent; no secrets in the file; only Kong publishes a host port, bound to `127.0.0.1`, service ports stay on the internal network; the single development exception is the opt-in `deploy/docker-compose.dev.yml`, never loaded by default, which publishes PostgreSQL and RabbitMQ on `127.0.0.1` only Done: merged with the start-command update (F1-08), 59 tests | P | [x] |
| I1-05 | Outbox relay in `libs/platform`: polling publisher with publisher confirms, marks rows as sent, configurable interval; integration test with a real RabbitMQ (skipped when unavailable) | implementer | I1-03 | Row published exactly once after broker restart in test; relay runnable as a process entry point Done (with F1-16): merged `2751d93`; exactly-once after broker restart verified. | P | [x] |
| I1-06 | Identity service skeleton | implementer | I1-03 | See skeleton criteria below; `outbox` table present Done: merged `9bb485d` (customers and channel_identities per SAD 8.1). | P | [x] |
| I1-07 | Restaurant service skeleton | implementer | I1-03 | Skeleton criteria; `outbox` table present Done: merged `0742bd6`. | P | [x] |
| I1-08 | Catalog service skeleton with stub `POST /internal/catalog/price-quote` returning fixed prices from seed data | implementer | I1-03 | Skeleton criteria; `outbox` and `processed_events` present; price-quote matches contract Done: merged `2e2117d`. | P | [x] |
| I1-09 | Conversation service skeleton with stub `POST /v1/chat/messages` that forwards a fixed fake order to Order (no LLM, so a normal implementer) | implementer | I1-03 | Skeleton criteria; pgvector extension enabled in migration; `outbox` and `processed_events` present Done: merged `6b17bd8`; key hashing fix follows. | P | [x] |
| I1-10 | Order service skeleton with `POST /internal/orders` calling Catalog price-quote, idempotency key handling, `OrderCreated` written to outbox | implementer | I1-03 | Skeleton criteria; duplicate `Idempotency-Key` returns the same order; price snapshotted in `order_items`; status machine of SAD 10.5 as domain rules with unit tests Done: merged `bafdc9b`; a never-seen tenant counts as active (Iteration 1). | P | [x] |
| I1-11 | Notification service skeleton consuming `order.*` and logging "would notify" with `processed_events` | implementer | I1-03 | Skeleton criteria; duplicate event has no second log entry Done: merged `7a20d18`; log event `would_notify`. | P | [x] |
| I1-12 | Analytics service skeleton consuming `order.*`, `suggestion.*`, `customer.*` and incrementing a counter table | implementer | I1-03 | Skeleton criteria; counter idempotent Done: merged `30c9d47`; tables `event_counters`, `daily_sales` (`suggestion_stats` comes with the Iteration 2 suggestion events). | P | [x] |
| I1-13 | `gateway/kong.yml.tmpl`: routes for the SAD 11.2 public paths, `key-auth`, `jwt`, `rate-limiting`, `correlation-id` plugins, client `X-Tenant-Id` stripped and set from the key or JWT claim, internal paths not routed | implementer | I1-04 | `kong config parse` passes; request without key is rejected; `/internal/*` unreachable through Kong. Credentials: Kong OSS cannot resolve vault references, so the template is rendered from `.env` at container start (option A, decided 2026-11-14); a manager may use every staff path (2026-11-18). Done: merged `8ea95ce`, 324 tests | P | [x] |
| I1-14 | GitHub Actions CI: per-service jobs triggered by path filters (ruff, pytest, contract tests), a `contracts` job validating JSON Schemas and OpenAPI, uv with Python 3.12 | implementer | I1-01 (starts right after its merge, parallel with I1-02) | Workflow passes on `main`; changing one service runs only that service's job plus the light structure check (dedicated workflow for the structural tests, also triggered on `deploy/**`, `gateway/kong.yml` and `.env.example`); each job installs with `uv sync --package <svc>-service` plus the dev tools (F1-06); decisions recorded as ADR-15. Done: merged `72b723b` with ADR-15 (`b653773`), 66 tests; first GitHub run pending the human's push | P | [x] |
| I1-15 | Fake order end to end: `POST /v1/chat/messages` through Kong → Conversation → Order → Catalog → outbox → RabbitMQ → Notification log and Analytics counter; e2e pytest against Docker Compose | implementer | I1-05, I1-06 to I1-13 | Test passes locally; `correlation_id` identical in all service logs for the request | — | [x] |
| I1-16 | Acceptance and contract tests: Schemathesis against each service's OpenAPI, event schema tests for every publisher and consumer, SC-04 style test (Notification down, event delivered once after restart) | reviewer | I1-15 | All tests pass; report lists any SAD deviation with section numbers Done: merged `843c60a`; 859 tests, Docker acceptance 10 passed. | — | [x] |
| I1-17 | Iteration 1 documentation: per-service READMEs, `CHANGELOG.md`, backlog statuses, ADRs for decisions taken during the iteration (e.g. outbox polling interval) | docs-writer | I1-16 | Docs match code; human approves merge Done: merged `4db503b` with ADR-17. | — | [x] |

Skeleton criteria for I1-06 to I1-12: service folder in src layout (ADR-14) with
`src/<name>_service/{api,application,domain,infrastructure}/` and `tests/` beside `src/`,
FastAPI app built with the platform factory, Alembic baseline
migration, Dockerfile based on Python 3.12, `/health/live` and `/health/ready` implemented
(ready checks database and broker), unit tests passing, exported OpenAPI compatible with
`contracts/openapi/<service>.yaml`, verified by Schemathesis (ADR-16), logs carry `correlation_id`. The Dockerfile lives at
`services/<name>/Dockerfile`; the service block already exists in `deploy/docker-compose.yml`
(I1-04, profile `services`), so skeleton tasks do not edit the compose file.

### Follow-ups from the I1-01 review

| ID | Follow-up | Where it lands | Status |
| --- | --- | --- | --- |
| F1-01 | `contracts/events/README.md` cites SAD 7.1 (envelope) and 7.3 (routing keys) | Folded into the I1-01 branch | [x] |
| F1-02 | `deploy/README.md` cites SAD 8.1 and ADR-03 | Folded into the I1-01 branch | [x] |
| F1-03 | Import-boundary lint: every member is installed in one `.venv`, so a stray `import catalog_service` inside Order would pass locally. Add ruff `TID251` banned modules per service or import-linter contracts once real code exists | I1-03 (decided 2026-11-13: it edits `pyproject.toml` files, outside I1-14's `.github`-only scope) | [x] |
| F1-04 | Service template explains the importlib consequence (no bare-name imports between test modules; fixtures in `conftest.py`) | Folded into the I1-01 branch | [x] |
| F1-05 | `CHANGELOG.md` entry for I1-01 and ADR-14 (the ADR checklist asks for it) | I1-17 (docs-writer) Done in I1-17 (CHANGELOG). | [x] |
| F1-06 | CI decision: per-service jobs run root `uv sync` or `uv sync --package <svc>-service` plus the dev group. Decided 2026-11-13: `uv sync --package <svc>-service` plus the dev tools, so an undeclared dependency fails in CI instead of hiding behind the shared `.venv` | I1-14 | [x] |

### Follow-ups from the I1-14 and I1-04 reviews

Findings fixed in the fix round of each task are not listed. Decisions of 2026-11-13: Kong binds
`127.0.0.1`; no `restart:` policy until the Iteration 4 production profile; image tags stay
`pgvector/pgvector:0.8.1-pg16`, `rabbitmq:3.13.7-management`, `kong:3.9.1`.

| ID | Follow-up | Where it lands | Status |
| --- | --- | --- | --- |
| F1-07 | ADR-15 for the CI decisions (isolated environment per member, trigger set, structure check, SHA-pinned actions) and a one-line refinement of SAD 12.5 | docs-writer, branch `docs/I1-14`, merged `b653773` | [x] |
| F1-08 | Start command in `CLAUDE.md` and `README.md` becomes `docker compose --env-file .env -f deploy/docker-compose.yml up -d` (Compose reads `.env` beside the compose file) | Lead, on `main` with the I1-04 merge | [x] |
| F1-09 | Compose edits the skeleton tasks cannot avoid: `JWT_*` variables and key mount for Identity, public key for Kong, relay process, `bale-adapter` block | Lead edits on `main` with I1-05, I1-06, I1-13 and Iteration 2 | [ ] |
| F1-10 | Per-role `CONNECTION LIMIT` or pool budget on the shared PostgreSQL server; per-service RabbitMQ users instead of one administrator | I1-03 (pool budget), Iteration 4 hardening (users) | [x] |
| F1-11 | CI: lock the contract validator dependencies, run `redocly lint`, trigger a service pipeline on the OpenAPI contracts it consumes, make `cancel-in-progress` PR-only before a deploy step exists | Folded into the Iteration 2 task that touches the same files (decided 2026-12-09) | [ ] |
| F1-12 | Automate the live database isolation matrix and the init idempotency snapshot in the Docker-backed acceptance suite | I1-16 Done in I1-16 (`tests/acceptance/test_database_isolation.py`). | [x] |
| F1-13 | Kong: `KONG_HEADERS: "off"` and RFC 9457 bodies for gateway errors (401, 403, 429) | I1-13 | [ ] |
| F1-14 | Tool closure of the root `dev` group is importable from `src/` in CI; a tools-only group or per-member dev groups would remove `sync-member.sh` | I1-03 with F1-03 | [x] |
| F1-15 | Contract follow-ups from the I1-02 review: `X-Correlation-Id` on `default` and health responses; staff cancel requires a reason (if/then in `OrderCancelled`); only legal pairs in `OrderStatusChanged`; `operation-4xx-response` scoped to health paths instead of off; `MenuItemUpdated` must not carry `is_available` | Folded into the Iteration 2 task that touches the same files (decided 2026-12-09) | [ ] |
| F1-16 | Republish failed messages to the retry queues: a consumer loop in `libs/platform` that, on handler failure, publishes to `retry_target` with publisher confirms before acking, and to the DLQ after the last retry (SAD 6.3, 7.3) | With I1-05 (one platform task), wave 1 of 2026-11-18 | [x] |
| F1-17 | Consumer rule for I1-11 and I1-12: republish a failed message to its retry queue with publisher confirms before acknowledging, or a retry can be lost | I1-11, I1-12 briefs | [x] |
| F1-18 | Framework errors such as 405 answer a problem slug outside the contract table; map them or document them in `contracts/openapi/README.md` | I1-16 | [ ] |
| F1-19 | Starlette TestClient deprecation warning (httpx); silence or migrate | I1-17 or later | [ ] |
| F1-20 | Docs: `max_attempts: 3` means three delayed retries then the DLQ (ADR-16); ADR-15 install step after F1-14 (per-member dev groups); ADR-16 gains the JWT claims and gateway problem types | docs-writer, branch `docs/I1-03` | [x] |
| F1-21 | Per-tenant and per-user rate limits (SAD 13.1): Kong's `limit_by: consumer` puts all JWT callers in one bucket of 120/min, and limiting by `X-Tenant-Id` is not possible because rate-limiting runs before the post-function that sets it. Needs an ADR. Accepted for Iteration 1 (one tenant), decided 2026-11-18 | Iteration 4 hardening, with an ADR | [ ] |
| F1-22 | Kong's own 502, 503, 504 answers as problem+json (SAD 11.1) | Folded into the Iteration 2 task that touches the same files (decided 2026-12-09) | [ ] |
| F1-23 | Enforce the 15-minute token lifetime at the gateway: `maximum_expiration: 900` on the JWT plugin (SAD 13.1) | I1-06 (with Identity's token issuing) or Iteration 2 | [ ] |
| F1-24 | Platform-admin tokens reach Restaurant without `X-Tenant-Id`, while the contracts require it on every `/v1` path; settle when the admin endpoints are added to the contracts | Iteration with `/v1/admin/*` | [ ] |
| F1-25 | Kong reads the JWT public key from the same `secrets/jwt_public.pem` that Identity uses, so there is one source (extends F1-09) | I1-06 | [ ] |
| F1-26 | A wrong HTTP method answers 404, not 405 (Kong router limitation); note it in `contracts/openapi/README.md` | Folded into the Iteration 2 task that touches the same files (decided 2026-12-09) | [ ] |
| F1-27 | Relay: retry the first broker connection instead of exiting; alert when an outbox row's `attempts` exceeds a threshold (head-of-line blocking); consumers must not depend on event order (recorded in ADR-17, done) | F1-09 (compose restart policy), I1-17 | [ ] |
| F1-28 | Restaurant: bind the event's `correlation_id` in the registration log line (strict xfail test exists); use a repository port instead of importing models in the use case | Restaurant admin-endpoint task | [ ] |
| F1-29 | Identity and Restaurant duplicate `infrastructure/broker.py` (background broker connection); move it and the consumer supervisor (Notification `ConsumerWorker`, Analytics `BackgroundConsumer`) to `libs/platform`; four copies exist | Next platform task Done: merged `f6fd230`; relay runs in each publishing service's web process (decided 2026-11-18). | [x] |
| F1-30 | Catalog: Row-Level Security on Catalog and Order tables (SAD 8.2 point 5, ADR-03) with a non-owner role and a per-transaction tenant setting (touches `deploy/`) | Before the Iteration 2 menu writes | [ ] |
| F1-31 | Catalog seed migration `0002` puts the `rest_42` demo menu into every environment; make it development-only before release | I1-17 note, Iteration 4 | [ ] |
| F1-32 | Replace the hand-written YAML scanners and test JSON Schema validators with PyYAML, jsonschema and Schemathesis (added to the dev groups 2026-11-18) | I1-16 Done in I1-16 (PyYAML and jsonschema replace the scanners in the service contract tests). | [x] |
| F1-33 | Analytics report day: events are bucketed by UTC date, so orders between 00:00 and 03:30 Tehran time land on the previous day; use the tenant's local day (Asia/Tehran) | Before the Iteration 4 report task | [ ] |
| F1-34 | Analytics revenue counts only `OrderCreated.total`; apply `OrderUpdated` deltas and subtract `OrderCancelled` (needs `total` on `OrderCancelled`, D1-04) | Before the Iteration 4 report task | [ ] |
| F1-35 | Analytics: add `suggestion_stats` with the Iteration 2 suggestion events and align the SAD 8.1 row (docs-writer) | Iteration 2 | [ ] |
| F1-36 | Docs: SAD 10.4 still says "nack, retry"; the runner republishes to the retry queue with confirms, then acks (F1-17). README notes: Notification sends `OrderUpdated` to staff; I1-15 asserts the `would_notify` log line with `correlation_id` | I1-17 Done in I1-17 (SAD 10.4; README notes). | [x] |
| F1-37 | Consistency: Notification handlers import the ORM model (Analytics uses a store port); Analytics runs its consumer on the API engine (Notification uses a one-connection engine) | With F1-29 Done with F1-29 (Notification handler port left as is). | [x] |
| F1-38 | Known limit of the rule-based fallback extractor: a quantity placed after a split item name is dropped (trial of 15 colloquial messages: 14 correct; «هم برگر مرغ ميخوام دو تا» ordered 1 instead of 2). The LLM path handles it; improve the fallback parser or re-measure with the LLM on the corrected golden set | Iteration 2 live accuracy run | [ ] |

### Contract debt from I1-02 (recorded 2026-11-14)

Gaps found while writing the contracts. The SAD stays as is until the decision is taken.

| ID | Debt | Decided in | Status |
| --- | --- | --- | --- |
| D1-01 (G2) | SAD 11.3 has no internal cancel endpoint, so Conversation cannot execute the `cancel_order` intent (FR-05). Proposed: `POST /internal/orders/{order_id}/cancel` by ADR | Iteration 2 | [ ] |
| D1-02 (G3) | Nothing registers a member customer, so `CustomerRegistered` is never published. Proposed: an internal registration endpoint in Identity | Iteration 2 | [ ] |
| D1-03 (G4) | No `RestaurantReactivated` event: suspension is one-way. Record as debt in SAD 16.2 or add the event by ADR | Iteration 4 | [ ] |
| D1-04 (G7) | `OrderCancelled` has no `total`; Analytics needs it to subtract a cancelled sale. Add as an optional field (SAD 7.4 rule 1) | Iteration 4 | [ ] |
| D1-05 (G8) | SAD diagrams miss Identity → RabbitMQ (12.2) and the Conversation → Catalog snapshot call (6.1, 12.2) | Iteration 1, I1-17 Done in I1-17 (SAD 6.1, 12.2). | [x] |

## Iteration 2 — Ordering core: plan toward the demo (2026-12-09)

Demo goal: a Persian message sent by direct API call through Kong becomes an order, followed by
one rule-based suggestion that can be accepted or declined. All agents run on Sonnet (passed
explicitly). Lean mode: reviews only for I2-05 and I2-07.

| ID | Task | Needs | Status |
| --- | --- | --- | --- |
| I2-01 | `LLMProvider` and `EmbeddingProvider` in Conversation: configurable OpenAI-compatible client (base URL, chat model, embedding model, vector size, timeout; no provider-specific code) and a deterministic stub; ports are in `application/llm_ports.py`; F1-11 folds in if the CI lock is touched | — | Done: merged `0d212f1`; breaker not yet wired into the factory (I2-05). | [x] |
| I2-02 | Persian text normalization (digits, letter variants, colloquial forms), pure code | — | Done: merged `3c81123`; retrieval must use the variant that leaves number words alone (I2-04). | [x] |
| I2-03a | Catalog publishes `MenuItemUpdated`, `MenuItemAvailabilityChanged`, `PromotionActivated`, `PromotionExpired` (with complements) through the outbox | — | Done: merged `980b068`; Catalog events and `publish_menu` command. | [x] |
| I2-03b | Conversation menu projection with embeddings, consumer of `catalog.*`, snapshot rebuild | I2-01, I2-03a | Done: merged with I2-06 (`0003_merge` migration); embedding call runs inside the consumer transaction (pool of 1). | [x] |
| I2-04 | Hybrid retrieval (pgvector + trigram) over the projection | I2-01, I2-03b Done: merged; eval on the draft golden set with stub embeddings gave recall@8 1.000 (lexical alone); floors need re-tuning with a real embedding model. | [x] |
| I2-05 | Structured extraction restricted to retrieved candidate IDs, SAD 9.3 validation; live accuracy run needs the golden set and an API key; ADR-13 after it | I2-01, I2-04 | Done: merged `400eb32`; rule-based fallback runs without a key; the live LLM path is tested with stubs only (needs the key, `LLM_PROVIDER=openai` and the corrected golden set; the breaker is wired in the factory). | [x] |
| I2-06 | Rule-based suggestion engine, accept and decline buttons, `Suggestion*` events, Order edits through the existing PATCH (F1-15 folds in) | I2-03a | Done: merged; the real `MenuReader` over the projection is wired in I2-07. | [x] |
| I2-07 | Chat pipeline replaces the stub: normalize, retrieve, extract, order, suggest; template reply fallback, optional LLM phrasing | I2-02, I2-05, I2-06 | Done: merged `400eb32`; remove, change and cancel by chat answer 'not supported' (D1-01). | [x] |
| I2-08 | Demo end-to-end test and demo script (F1-22 and F1-26 fold in if the gateway route is touched) | all above | Done: merged `400eb32`; `scripts/demo/demo.sh` and `demo.ps1` both run on a fresh stack; e2e (2) and acceptance (10) pass. | [x] |

Earlier high-level list for reference:

### Iteration 2 — high-level scope

AI-core tasks in Conversation (retrieval, extraction, suggestion engine, prompt work) are
delegated to the implementer with `model: fable`, `effort: high` from this iteration on.

- Text normalization for Persian digits, spelling variants and colloquial forms (C-06).
- Hybrid retrieval over `menu_projection`: pgvector + pg_trgm, top-k candidates (SAD 9.1).
- `LLMProvider` and `EmbeddingProvider` abstractions with an OpenAI-compatible implementation
  and a stub for tests (SAD 9.7); structured extraction with candidate-restricted IDs (SAD 9.3).
- Catalog: real menu, aliases, availability, `MenuItemUpdated` and
  `MenuItemAvailabilityChanged` publishing; Conversation projection consumer and snapshot rebuild.
- Order: full validation against Catalog, item edits in `CREATED`, 409 `item_unavailable`.
- Bale adapter with long polling, rendering `quick_replies` as inline buttons (SAD 9.6).
- Scenario cards SC-01 and SC-03; first QA-AI1 measurement on the 200-conversation set.

## Iteration 3 — Suggestions and notifications (high level)

- Promotions and complement rules in Catalog with events; suggestion engine of SAD 9.4.
- Deterministic button path (accept/decline), `SuggestionShown/Accepted/Declined` events.
- Notification service: templates, Bale delivery to staff and customers, retries and DLQ.
- Staff order queue and status transitions (`GET /v1/orders`, `PATCH .../status`, cancel).
- Circuit breaker and fallback menu buttons for LLM outages (SAD 6.3, 9.5).
- Scenario cards SC-02 and SC-04; scenarios 10.1 and 10.2 fully working.

## Iteration 4 — Reporting and hardening (high level)

- Analytics reports (`/v1/reports/suggestions`, `/v1/reports/sales`).
- Demo web chat adapter; Flutter Web panels as additional clients (optional).
- Load test with Locust (200 concurrent conversations, QA-P1, QA-S1); failure tests stopping
  Notification and RabbitMQ under load (QA-A1, QA-R1).
- Security tests: cross-tenant access and prompt-injection set (QA-SEC1, QA-SEC2).
- Release 1.0, production compose profile with Nginx TLS and backups.

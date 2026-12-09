# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
iteration numbers from the SAD (section 17.1) until the first tagged release.

## [Unreleased]

Nothing yet after Iteration 1.

## Iteration 1: architecture skeleton (2026-11 to 2026-12)

One fake order now flows from the gateway to the notification log and the analytics counter,
all in Docker Compose (tasks I1-01 to I1-15; the I1-16 acceptance tests and this
documentation follow).

### Repository and tooling

- uv workspace with Python 3.12, ruff and pytest configuration, and the folder layout of
  SAD 12.4 (I1-01). ADR-14: src layout for every member (`src/<name>_service/`,
  `src/platform_lib/`).
- Service template README and import-boundary lint (F1-03).

### Contracts

- Event envelope and 14 event JSON Schemas with examples and `registry.json`; one OpenAPI 3.1
  document per service (I1-02). ADR-16 records where the contracts add to the SAD.

### Platform library (`libs/platform`)

- Settings, JSON logging with `correlation_id`, app factory with `/health/live` and
  `/health/ready`, RFC 9457 errors, tenant middleware, outbox and `processed_events` mixins,
  RabbitMQ topology and consumer runner with retry queues and DLQ (I1-03).
- Outbox relay with publisher confirms and `FOR UPDATE SKIP LOCKED` (I1-05).
- Background supervisors that run the relay and consumers in each service's web process
  (F1-29). ADR-17.

### Services

- Identity, Restaurant, Catalog, Conversation, Order, Notification and Analytics skeletons,
  each with an Alembic baseline, Dockerfile, health checks and unit tests (I1-06 to I1-12).
- Catalog price quote and snapshot; Order creation with idempotency key, price snapshot and
  status machine; Conversation stub chat endpoint; Notification `would_notify` log; Analytics
  idempotent counters and daily sales.
- Fix: Conversation hashes idempotency keys longer than 255 characters (ADR-16).

### Infrastructure and CI

- `deploy/docker-compose.yml`: PostgreSQL 16 with pgvector (seven databases and users),
  RabbitMQ 3.13, Kong DB-less, services behind the `services` profile (I1-04).
- `gateway/kong.yml.tmpl`: public routes, `key-auth`, `jwt`, rate limiting, correlation ID,
  `X-Tenant-Id` set by the gateway (I1-13).
- One path-filtered GitHub Actions pipeline per member, a `contracts` workflow and a structure
  check (I1-14). ADR-15.
- End-to-end test of the fake order against Docker Compose in `tests/e2e` (I1-15).

### Documentation

- `docs/decisions.md`: ADR-14, ADR-15, ADR-16 and ADR-17 (in-process workers, at-least-once
  delivery without ordering, republish-then-ack retries).
- Per-service READMEs, root README with current state and known limitations.
- SAD: 10.4 retry flow, Conversation to Catalog snapshot call (6.1, 12.2), Identity to
  RabbitMQ (12.2), 4.2 `RestaurantRegistered`, 12.5 wording.

## Iteration 0: bootstrap (2026-11)

### Added

- Software Architecture Document moved to `docs/architecture/SAD.md`.
- `CLAUDE.md` with project rules, architecture invariants, team roles and human checkpoints.
- `docs/decisions.md`: ADR log seeded with ADR-01 to ADR-12 and a template.
- `docs/backlog.md`: iterations 0 to 4, Iteration 1 broken into tasks.
- Claude Code agent definitions (`implementer`, `reviewer`, `docs-writer`), project settings and a ruff formatting hook.
- `.gitignore`, `.env.example`, `.python-version` (3.12), MIT `LICENSE`, `README.md`.

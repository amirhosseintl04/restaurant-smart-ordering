# Restaurant Smart Ordering

A multi-tenant SaaS that takes restaurant orders from a natural Persian conversation, places
them, and offers upsell suggestions grounded in that restaurant's real menu. Customers chat
through the Bale bot; restaurant staff and managers use a panel; the platform runs as a set of
independent microservices.

## Course information

| Field | Value |
| --- | --- |
| Course | Software Engineering, Faculty of Computer Engineering, Yazd University |
| Instructor | Dr. Mohammad Ali Zare Chahooki |
| Author | Amirhossein Talavatifard |
| Deliverable focus | Microservice design, architecture reasoning and documentation |

## Architecture

The system is designed as **microservices with hybrid communication**: the critical ordering
path (Conversation → Order → Catalog) is synchronous REST behind a Kong API Gateway, and all
side effects (notifications, analytics, read-model updates) flow as events through RabbitMQ
with a transactional outbox and idempotent consumers. The AI core uses retrieval-augmented
generation: the LLM only chooses among retrieved menu candidates and phrases replies; prices,
availability and suggestions are decided by deterministic rules and source-of-truth data.

- **Software Architecture Document (source of truth):** [`docs/architecture/SAD.md`](docs/architecture/SAD.md)
- **Architecture Decision Records:** [`docs/decisions.md`](docs/decisions.md)
- **Backlog and iteration plan:** [`docs/backlog.md`](docs/backlog.md)
- **Working rules for contributors and agents:** [`CLAUDE.md`](CLAUDE.md)

Services: Identity, Restaurant, Catalog, Conversation, Order, Notification, Analytics.
Stack: Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, PostgreSQL 16 + pgvector, RabbitMQ 3.13,
Kong Gateway, Docker Compose, GitHub Actions.

## Repository layout

```text
services/        one uv member per microservice: src/<name>_service/{api,application,domain,infrastructure}/ + tests/
adapters/        channel adapters (Bale first, package bale_adapter)
gateway/         Kong declarative configuration
contracts/       OpenAPI specs and event JSON Schemas (written before code)
libs/platform/   package platform_lib: shared technical code only (logging, outbox relay, envelope, health)
deploy/          docker-compose.yml and infrastructure init scripts
docs/            SAD, ADR log, backlog
.claude/         agent definitions, hooks and project settings for the AI workflow
```

## Current state (after Iteration 1)

The architecture skeleton runs end to end. One fake order flows through the whole stack:

```text
POST /v1/chat/messages (Kong, API key)
  -> Conversation (stub) -> Order -> Catalog price quote
  -> outbox -> RabbitMQ (domain.events) -> Notification (`would_notify` log) and Analytics (counters)
```

All seven services, Kong, PostgreSQL and RabbitMQ start in Docker Compose with health checks,
and the same `correlation_id` appears in every service log for the request (SAD 10.1, 13.2).
Per-service details are in each `services/<name>/README.md`; the contracts are in
[`contracts/`](contracts/) and the decisions of the iteration in
[ADR-14 to ADR-17](docs/decisions.md).

### Start the stack

```bash
cp .env.example .env     # placeholders only; see deploy/README.md for what to change
docker compose --env-file .env -f deploy/docker-compose.yml --profile services up -d --build
```

Without `--profile services` only the infrastructure starts. See [`deploy/README.md`](deploy/README.md).

### End-to-end test

```bash
uv run pytest tests/e2e      # needs Docker; builds eight images on the first run
```

It starts a throwaway Compose project, sends the fake order through Kong and checks Order,
Notification, Analytics and the `correlation_id` in the logs. It is not part of the default
`uv run pytest`; see [`tests/e2e/README.md`](tests/e2e/README.md).

### Continuous integration

One path-filtered GitHub Actions pipeline per workspace member, plus a `contracts` workflow and
a light structure check; each job installs only its own member (ADR-15, workflows in
[`.github/workflows/`](.github/workflows/)).

## Demo

The chat pipeline runs without any API key: with `LLM_PROVIDER=stub` (the default in
`.env.example`) a deterministic rule-based extractor and a hash-based embedding stand in for
the LLM. Prices, availability and totals always come from Catalog and Order.

**Prerequisites:** Docker Desktop (Compose v2) and `curl`; the first build takes several minutes.

**Start and run** (one command builds the stack, loads the menu projection and sends the
four messages through Kong):

```bash
cp .env.example .env                  # once, placeholders only
bash scripts/demo/demo.sh             # Linux, macOS, Git Bash
powershell -File scripts/demo/demo.ps1   # Windows PowerShell
```

By hand: `docker compose --env-file .env -f deploy/docker-compose.yml --profile services up -d --build --wait`,
then `docker compose --env-file .env -f deploy/docker-compose.yml --profile services exec conversation-svc python -m conversation_service.rebuild_projection --tenant rest_42`.

**What you see**, for tenant `rest_42`: (1) «دو تا همبر مرغ با یه نوشابه خانواده» places an
order (total 410000) and offers a suggestion; (2) the accept button action adds it and Order
returns the new total (458000); (3) «سیب زمینی چنده؟» is answered with the menu price;
(4) «هوا چطوره؟» gets a polite out-of-scope reply. The script also prints the Notification
`would_notify` log lines of the new order. `uv run pytest tests/e2e` checks the same flow.

**Demo menu of `rest_42`** (20 items, prices in Toman; Catalog migration `0004`). Promotions are
active until 2030 and applied by Catalog at order time.

| id | name | category | price | promotion |
| --- | --- | --- | --- | --- |
| p_12 | همبرگر مرغ | برگر | 185000 | |
| p_13 | همبرگر گوشت | برگر | 230000 | |
| p_14 | چیزبرگر | برگر | 215000 | |
| p_44 | سیب‌زمینی سرخ‌کرده | پیش‌غذا | 60000 | 20 % |
| p_45 | حلقه پیاز | پیش‌غذا | 55000 | 25 % |
| p_46 | سالاد فصل | پیش‌غذا | 50000 | |
| p_47 | ناگت مرغ | پیش‌غذا | 120000 | |
| p_61 | کباب کوبیده | کباب | 280000 | |
| p_62 | جوجه کباب | کباب | 320000 | |
| p_63 | کباب برگ | کباب | 450000 | |
| p_71 | پیتزا مخصوص | پیتزا | 340000 | |
| p_72 | پیتزا پپرونی | پیتزا | 310000 | |
| p_73 | پیتزا مرغ و قارچ | پیتزا | 295000 | |
| p_31 | نوشابه خانواده | نوشیدنی | 40000 | |
| p_32 | دوغ | نوشیدنی | 30000 | |
| p_33 | آب معدنی | نوشیدنی | 15000 | 10 % |
| p_34 | لیموناد | نوشیدنی | 55000 | |
| p_81 | تیرامیسو | دسر | 95000 | 15 % |
| p_82 | براونی | دسر | 85000 | |
| p_83 | بستنی سنتی | دسر | 70000 | |

Example messages and the suggestion they trigger (one per reply, two per order; manager
priority first, then promotion, SAD 9.4):

| message | order | suggestion |
| --- | --- | --- |
| دو تا همبر مرغ با یه نوشابه خانواده | 410000 | fries, promotion (p_44) |
| یه چیزبرگر و ناگت | 335000 | fries, promotion (p_44) |
| یه کوبیده و یه دوغ | 310000 | بستنی سنتی, complement (p_83) |
| سه تا جوجه کباب با نوشابه | 1000000 | دوغ, complement (p_32) |
| دو تا پیتزا پپرونی | 620000 | لیموناد, complement (p_34) |
| یه براونی | 85000 | تیرامیسو, promotion (p_81) |
| یه همبر | no order | the bare word «همبر» is deliberately not an alias of one burger; the bot answers that it cannot place it |

### Presentation UI

For a talk, a local chat page shows the customer view and, under every exchange, the API call
behind it. Start the demo first (`powershell -File scripts/demo/demo.ps1`), then run ONE command
in Windows PowerShell and open http://127.0.0.1:8080:

```powershell
uv run python scripts/demo/ui.py
```

Each exchange has a collapsed "API" panel: method and URL, headers (the key is masked), JSON
body, the equivalent `curl` command (with a copy button), status, latency and the pretty-printed
response. The "Notification log" button lists the last `would_notify` lines. The key comes from
`GATEWAY_ADAPTER_API_KEY` or `--api-key` (default `replace-me`) and never reaches the browser;
`--port` and `--gateway` are optional. Stop with Ctrl+C.

**Use a real LLM later:** in `.env` set `LLM_PROVIDER=openai`, `LLM_API_BASE`, `LLM_API_KEY`,
`LLM_MODEL`, `EMBEDDING_MODEL` and `EMBEDDING_DIM`, restart `conversation-svc`, and rebuild the
projection (embeddings change). Check the provider first with
`services/conversation/scripts/llm_smoke.py`. On any LLM error or an open circuit breaker the
rule-based extractor takes over.

**Stop:** `docker compose --env-file .env -f deploy/docker-compose.yml --profile services down -v`.

### Known limitations after Iteration 1

- A never-seen tenant counts as active in Order, because no registration flow exists yet.
- The Catalog demo seed (`rest_42`) is applied in every environment, not only development (F1-31).
- No PostgreSQL Row-Level Security yet; tenant isolation relies on `tenant_id` in every query (F1-30).
- The gateway rate limit is one bucket shared by all JWT callers, not per tenant or user (F1-21).
- (Closed by the demo task) `POST /v1/chat/messages` now runs retrieval, extraction and the
  suggestion engine; removing items, changing quantities and cancelling are not supported yet.
- Analytics revenue counts only `OrderCreated.total`; edits and cancellations are ignored (F1-34).
- Kong answers a wrong HTTP method with 404 and its own 5xx errors are not problem+json
  (F1-22, F1-26).
- The rule-based fallback extractor drops a quantity placed after a split item name
  («هم برگر مرغ ميخوام دو تا» orders 1); the LLM extraction path handles it (F1-38).
- A bare «همبر» gets no order, because no burger has it as an alias and there is no clarifying
  question yet; the customer must name the burger.
- A promoted item without a complement link (for example آب معدنی) can be suggested after a
  dessert or drink order: SAD 9.4 candidates are the complements plus all items with an active
  promotion.

## How the agent workflow works

Development is run by a Lead agent (Claude Code) with three specialised subagents defined in
[`.claude/agents/`](.claude/agents/). Every change goes through a human checkpoint.

1. **Lead** plans each iteration from the SAD, writes the contracts, and commits shared code
   to `main`. The human approves the iteration plan.
2. **implementer** receives one task, works in its own git worktree on a `feat/<task-id>`
   branch, writes unit tests, runs them and commits. AI-core tasks in the Conversation service
   (retrieval, extraction, suggestions, prompts) use the strongest model at high effort.
3. **reviewer** branches from the feature tip (`review/<task-id>`), checks the change against
   the SAD, the contracts and the architecture rules, adds acceptance and contract tests, runs
   the full suite and recommends merge or not.
4. The **human** approves every merge to `main` and any change to contracts or architecture;
   architecture changes are recorded as ADRs.
5. **docs-writer** keeps `docs/`, READMEs and the changelog in sync after merges.

Project settings in `.claude/settings.json` allow git, pytest, ruff and Docker Compose
commands, prompt before pushes and merges, deny force pushes and reading `.env` secrets, and run
a hook that formats and lints every edited Python file with ruff.

## Getting started

Prerequisites: [uv](https://docs.astral.sh/uv/), Git, Docker Desktop.

```bash
git clone https://github.com/amirhosseintl04/restaurant-smart-ordering.git
cd restaurant-smart-ordering
cp .env.example .env          # fill in local values; .env is git-ignored
uv sync                       # provisions Python 3.12 from .python-version
uv run pytest
docker compose --env-file .env -f deploy/docker-compose.yml up -d   # infrastructure only; add --profile services for the seven services
```

## License

Released under the MIT License. See [`LICENSE`](LICENSE).

# LLM Gateway

A multi-provider LLM gateway built with FastAPI. It provides one normalized chat-completions
API for OpenAI, Anthropic Claude, and Ollama, with team API-key authentication, distributed
request/token quotas, persistent usage accounting, and daily/monthly spending budgets.

> **Status:** Phase 4. Provider adapters, team authentication, Redis quotas, configurable model
> pricing, transactional budget reservations, and persistent usage reconciliation are included.
> Provider fallback, circuit breakers, and observability are planned for later phases.

## Features

- Shared provider interface for OpenAI, Anthropic, and Ollama.
- Normalized FastAPI chat-completions endpoint.
- Persisted teams and API-key records; only SHA-256 API-key digests are stored.
- Admin-token-protected team, key, pricing, budget, and usage-report endpoints.
- Atomic Redis Lua token buckets for per-team request/minute and token/minute limits.
- Configurable USD pricing per million input/output tokens for each provider/model.
- Pre-inference daily and monthly budget reservations.
- Provider-reported token usage reconciliation and reservation refunds.
- Durable request-level usage history with model/provider, tokens, pricing snapshot, cost, status,
  and latency.
- Alembic migrations, Docker Compose, automated tests, Ruff, and GitHub Actions.

## Architecture

~~~text
Client
  |
  | Authorization: Bearer lgw_...
  v
FastAPI Gateway
  |
  +---- API Key Authentication -------- PostgreSQL
  |
  +---- Per-Team Rate Limits ----------- Redis Lua
  |
  +---- Budget Reservation ------------ PostgreSQL
  |
  +---- Usage and Cost Reconciliation - PostgreSQL
  |
  v
Provider Registry
  +---- OpenAI
  +---- Anthropic
  +---- Ollama
~~~

## Requirements

- Python 3.11 or newer.
- PostgreSQL 14+ and Redis 6+ for multi-tenant deployment.
- API credentials for the hosted providers being used.
- Ollama and the selected model when using local inference.
- Docker Compose (recommended for local infrastructure).

## Run with Docker Compose

1. Copy .env.example to .env.
2. Set a long random ADMIN_API_TOKEN; add provider credentials for the models you will use.
3. Start the stack:

   ~~~bash
   docker compose up --build
   ~~~

Docker Compose starts PostgreSQL, Redis, and the gateway. The gateway container runs Alembic
migrations before starting Uvicorn. The API is available at http://localhost:8000 and its
interactive documentation at http://localhost:8000/docs.

## Run locally without Docker

~~~bash
python -m venv .venv
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload
~~~

Set DATABASE_URL, REDIS_URL, ADMIN_API_TOKEN, and provider settings in .env. For isolated
development, DATABASE_URL may use sqlite+aiosqlite:///./llm_gateway.db. PostgreSQL is
recommended for deployment and concurrent team-budget reservations.

## Provision a team and API key

Administrative endpoints require the X-Admin-Token header. The token is read from
ADMIN_API_TOKEN; the administrative API returns HTTP 503 when no admin token is configured.

### Create a team with optional budgets

~~~bash
curl -X POST http://localhost:8000/admin/v1/teams \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -d '{
    "name": "analytics",
    "requests_per_minute": 30,
    "tokens_per_minute": 30000,
    "daily_budget_usd": "5.00",
    "monthly_budget_usd": "100.00"
  }'
~~~

Budget values are denominated in USD. Omit a budget or set it to null for an unlimited period.
Save the returned team ID for API-key creation.

### Create a team API key

~~~bash
curl -X POST http://localhost:8000/admin/v1/teams/TEAM_ID/api-keys \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -d '{"name": "analytics-service"}'
~~~

The plaintext key is returned once. Store it in a secret manager. The database stores only its
SHA-256 digest and a short display prefix.

### Revoke a key

~~~bash
curl -X DELETE http://localhost:8000/admin/v1/api-keys/API_KEY_ID \
  -H "X-Admin-Token: $ADMIN_API_TOKEN"
~~~

A revoked key immediately fails subsequent authentication checks.

## Configure model pricing

The gateway requires an active price record for the exact provider/model combination before
allowing inference. This is intentional: an unknown model is never silently treated as free.

Prices are configured in USD per one million input tokens and USD per one million output
tokens. Set the values from the provider's current pricing documentation for the model and
pricing tier you actually use; provider prices can change.

### Add or update a model price

~~~bash
curl -X PUT http://localhost:8000/admin/v1/model-pricing \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -d '{
    "provider": "openai",
    "model": "gpt-4o-mini",
    "input_price_per_million_usd": "SET_CURRENT_INPUT_RATE",
    "output_price_per_million_usd": "SET_CURRENT_OUTPUT_RATE",
    "is_active": true
  }'
~~~

Replace the two SET_CURRENT placeholders with decimal numbers before sending the request.
The endpoint is an upsert keyed by provider and model.

### Configure local Ollama pricing

Local inference has no per-token hosted API charge by default, but you can optionally account for
internal compute costs. For zero provider API cost:

~~~bash
curl -X PUT http://localhost:8000/admin/v1/model-pricing \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -d '{
    "provider": "ollama",
    "model": "llama3.2",
    "input_price_per_million_usd": "0",
    "output_price_per_million_usd": "0",
    "is_active": true
  }'
~~~

List configured prices:

~~~bash
curl http://localhost:8000/admin/v1/model-pricing \
  -H "X-Admin-Token: $ADMIN_API_TOKEN"
~~~

Each usage record stores a snapshot of the input/output rates used for that request. Updating a
price affects future requests and does not rewrite historical costs.

## Configure or change team budgets

~~~bash
curl -X PATCH http://localhost:8000/admin/v1/teams/TEAM_ID/budgets \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -d '{
    "daily_budget_usd": "10.00",
    "monthly_budget_usd": "200.00"
  }'
~~~

Send null for a field to remove that period's spending limit. Omit a field to leave its current
value unchanged.

## Gateway API

All /v1 endpoints require a team key in the Authorization header. Health endpoints remain
unauthenticated.

### Liveness and readiness

~~~bash
curl http://localhost:8000/health/live
curl http://localhost:8000/health/ready
~~~

Readiness checks the default provider configuration, database connectivity, and Redis
connectivity. It does not make a billable LLM request.

### List available models

~~~bash
curl http://localhost:8000/v1/models \
  -H "Authorization: Bearer $LLM_GATEWAY_API_KEY"
~~~

### Chat completion

~~~bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $LLM_GATEWAY_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "openai",
    "messages": [
      {"role": "user", "content": "Explain multi-tenant LLM gateways."}
    ],
    "max_tokens": 256
  }'
~~~

The provider field is optional. When omitted, DEFAULT_PROVIDER is selected. Supported
providers are openai, anthropic, and ollama.

## Usage and cost reports

Retrieve a team's usage summary and up to 100 most recent records in the requested inclusive
date range. The default range is the most recent 30 UTC calendar days.

~~~bash
curl "http://localhost:8000/admin/v1/teams/TEAM_ID/usage?start_date=2026-12-01&end_date=2026-12-31" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN"
~~~

The report includes request counts, success/failure counts, input/output/total tokens,
reconciled actual cost, pending budget reservations, and per-request model/provider, cost,
status, and latency.

## Rate-limit and budget behaviour

Each team has independent per-minute request and token buckets. Redis evaluates both buckets
atomically. Rejected requests receive HTTP 429 and a Retry-After header.

For a request admitted by the rate limiter, the gateway then:
1. Resolves the selected provider and exact model.
2. Estimates prompt tokens from UTF-8 input size and reserves the requested output-token ceiling.
3. Looks up the configured model price and reserves estimated cost against both daily and
   monthly team budgets in one database transaction.
4. Calls the model provider only after the reservation commits.
5. On success, calculates actual cost from the provider-reported input/output token usage,
   releases unused budget reservation, and records cost, tokens, provider/model, and latency.
6. On provider failure, releases the budget and token reservations, records a failed usage row,
   and keeps the request attempt counted against requests/minute.

Daily and monthly periods use UTC calendar boundaries. A team budget includes both settled spend
and outstanding reservations, so overlapping requests cannot each independently spend the
same remaining budget in PostgreSQL. The team row is locked during reservation to serialize
budget decisions for the same team.

The pre-call prompt-token estimate is admission control, not a provider tokenizer. The final
cost is based on provider-reported usage and the price snapshot saved with the request. If actual
provider usage costs more than the reservation, the actual amount is still recorded; subsequent
requests are blocked once the budget is exhausted.

A provider/model without an active price record returns HTTP 503 and is not called. Configure
pricing before enabling that model for client traffic.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| DEFAULT_PROVIDER | openai | Default LLM provider |
| DEFAULT_COMPLETION_MAX_TOKENS | 1024 | Completion ceiling and reservation |
| PROVIDER_TIMEOUT_SECONDS | 30 | Provider request timeout |
| DATABASE_URL | SQLite development URL | Async SQLAlchemy database URL |
| REDIS_URL | redis://localhost:6379/0 | Redis connection |
| REDIS_KEY_PREFIX | llm-gateway | Redis key namespace |
| ADMIN_API_TOKEN | unset | Secret protecting admin endpoints |
| OPENAI_API_KEY | unset | OpenAI credential |
| ANTHROPIC_API_KEY | unset | Anthropic credential |
| OLLAMA_BASE_URL | http://localhost:11434 | Ollama server URL |
| APP_ENV | development | Environment label |
| LOG_LEVEL | INFO | Logging level |

Never commit .env or expose provider credentials, ADMIN_API_TOKEN, or team API keys in source
control, logs, or client-side applications.

## Database migrations

~~~bash
alembic upgrade head
alembic downgrade -1
~~~

Migration 0002 adds team budget fields, model pricing, budget windows, and request-level usage
records. PostgreSQL is recommended for multi-instance concurrent budget enforcement.

## Tests and linting

~~~bash
python -m pytest
python -m ruff check .
~~~

CI runs a Redis service for Lua integration tests and validates the Alembic migration against
SQLite. Tests use fake model providers and do not require live model API calls or incur inference
charges.

## Roadmap

1. **Phase 1 — Gateway foundation:** FastAPI, provider interface, OpenAI adapter, health,
   configuration, tests, Docker, and CI.
2. **Phase 2 — Multiple providers:** Anthropic and Ollama adapters, provider registry, provider
   selection, and response normalization.
3. **Phase 3 — Multi-tenancy and rate limiting:** team records, hashed API keys, admin key
   lifecycle, authenticated endpoints, and Redis request/token buckets.
4. **Phase 4 — Budget management:** pricing registry, transactional reservations, persistent
   usage records, cost reconciliation, and daily/monthly team budgets.
5. **Phase 5 — Routing and resilience:** primary/fallback routes, bounded retries, circuit
   breakers, and provider health.
6. **Phase 6 — Observability:** OpenTelemetry traces, Prometheus metrics, and Grafana dashboards.
7. **Phase 7 — Verification and deployment:** resilience tests, load tests, hardening, CI/CD,
   and deployment documentation.
8. **Phase 8 — Evaluation and optimization:** quality evaluation and cost/latency-aware routing.

## Security boundary

Phase 4 adds persisted usage and budget controls, but this remains a portfolio system requiring
deployment hardening before public production use. Protect the admin token, use TLS at the edge,
restrict database/Redis network access, and keep provider credentials in a secret manager.
See SECURITY.md.

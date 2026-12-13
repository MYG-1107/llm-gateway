# LLM Gateway

A multi-provider LLM gateway built with FastAPI. It gives client applications one normalized
chat-completions API for OpenAI, Anthropic Claude, and Ollama, with team-level API-key
authentication and distributed request/token quotas.

> **Status:** Phase 3. Multi-provider integration, persisted team/API-key management, and
> Redis-backed per-team quotas are implemented. Cost budgets, provider fallback, circuit
> breakers, and observability are planned for later phases.

## Features

- Shared provider interface for OpenAI, Anthropic, and Ollama.
- Normalized FastAPI chat-completions endpoint.
- Persisted teams and API-key records using SQLAlchemy and PostgreSQL.
- High-entropy API keys; only SHA-256 digests are stored in the database.
- One-time display of newly created plaintext API keys.
- Admin-token-protected team, key-creation, and key-revocation endpoints.
- Authenticated model discovery.
- Atomic Redis Lua token buckets for per-team request/minute and token/minute limits.
- Token reservation before inference and unused-token refunds afterward.
- Alembic migrations, Docker Compose, automated tests, Ruff, and GitHub Actions.

## Architecture

~~~text
Client
  |
  | Authorization: Bearer lgw_...
  v
FastAPI Gateway
  |
  +---- API Key Authentication ---- PostgreSQL
  |
  +---- Team Quota Policy --------- PostgreSQL
  |
  +---- Atomic Token Buckets ------ Redis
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
- An API credential for the hosted LLM provider(s) being used.
- Ollama and the selected model when using local inference.
- Docker Compose (recommended for local infrastructure).

## Run with Docker Compose

1. Copy .env.example to .env.
2. Set a long random ADMIN_API_TOKEN; also add the provider key(s) you use.
3. Start the stack:

   ~~~bash
   docker compose up --build
   ~~~

Docker Compose starts PostgreSQL, Redis, and the gateway. The gateway container runs
Alembic migrations before starting Uvicorn. The gateway is available at
http://localhost:8000; API documentation is at http://localhost:8000/docs.

## Run locally without Docker

~~~bash
python -m venv .venv
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload
~~~

Set DATABASE_URL, REDIS_URL, ADMIN_API_TOKEN, and provider settings in .env. For an isolated
development setup, DATABASE_URL may use SQLite with the async driver:
sqlite+aiosqlite:///./llm_gateway.db. PostgreSQL and Redis are recommended for deployment.

## Provision a team and API key

Administrative endpoints require the X-Admin-Token header. The token is read from
ADMIN_API_TOKEN; the administrative API returns HTTP 503 when no admin token is configured.

### Create a team

~~~bash
curl -X POST http://localhost:8000/admin/v1/teams \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -d '{
    "name": "analytics",
    "requests_per_minute": 30,
    "tokens_per_minute": 30000
  }'
~~~

Save the returned team ID for API-key creation.

### Create a team API key

~~~bash
curl -X POST http://localhost:8000/admin/v1/teams/TEAM_ID/api-keys \
  -H "Content-Type: application/json" \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -d '{"name": "analytics-service"}'
~~~

The plaintext key is returned once. Store it in a secret manager. The database stores only its
SHA-256 digest and a short display prefix; the original secret cannot be retrieved later.

### Revoke a key

~~~bash
curl -X DELETE http://localhost:8000/admin/v1/api-keys/API_KEY_ID \
  -H "X-Admin-Token: $ADMIN_API_TOKEN"
~~~

A revoked key immediately fails subsequent authentication checks.

## Gateway API

All /v1 endpoints require an API key in the Authorization header. Health endpoints remain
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

The provider field is optional. When omitted, DEFAULT_PROVIDER is selected. Supported providers
are openai, anthropic, and ollama.

## Rate-limit behaviour

Each team has two independent per-minute policies:

- **Requests/minute:** one request token is consumed when a request is admitted.
- **Tokens/minute:** an estimated allowance is reserved before the provider is called.

The reservation uses UTF-8 prompt byte length plus message overhead and the request's max_tokens
ceiling. When max_tokens is omitted, DEFAULT_COMPLETION_MAX_TOKENS is applied as the gateway
completion ceiling. On success, unused reserved tokens are refunded using the provider's actual
usage. On upstream failure, the token reservation is refunded but the request attempt remains
counted.

Both buckets refill continuously over a 60-second window and are evaluated atomically in one
Redis Lua script. A rejected request receives HTTP 429, a structured error, and a Retry-After
header. Team request and token policies are isolated by team ID.

The token estimator is an admission-control estimate, not a provider tokenizer. A later cost
phase will persist exact usage and enforce spend budgets.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| DEFAULT_PROVIDER | openai | Default LLM provider |
| DEFAULT_COMPLETION_MAX_TOKENS | 1024 | Completion ceiling and default reservation |
| PROVIDER_TIMEOUT_SECONDS | 30 | Provider request timeout |
| OPENAI_API_KEY | unset | OpenAI credential |
| OPENAI_MODEL | gpt-4o-mini | Default OpenAI model |
| ANTHROPIC_API_KEY | unset | Anthropic credential |
| ANTHROPIC_MODEL | configured in settings | Default Claude model |
| OLLAMA_BASE_URL | http://localhost:11434 | Ollama server URL |
| OLLAMA_MODEL | llama3.2 | Default Ollama model |
| DATABASE_URL | SQLite development URL | Async SQLAlchemy database URL |
| REDIS_URL | redis://localhost:6379/0 | Redis connection |
| REDIS_KEY_PREFIX | llm-gateway | Redis key namespace |
| ADMIN_API_TOKEN | unset | Secret protecting admin endpoints |
| APP_ENV | development | Environment label |
| LOG_LEVEL | INFO | Logging level |

Never commit .env or expose ADMIN_API_TOKEN or a team API key in source control, logs, or
client-side applications.

## Database migrations

~~~bash
alembic upgrade head
alembic downgrade -1
~~~

The initial migration creates the teams and api_keys tables. Team limits are stored in the
database; short-lived token-bucket state is stored in Redis.

## Tests and linting

~~~bash
python -m pytest
python -m ruff check .
~~~

The suite uses temporary SQLite databases, fake providers, and a fake rate limiter. It does not
require PostgreSQL, Redis, or paid LLM API calls.

## Roadmap

1. **Phase 1 — Gateway foundation:** FastAPI, provider interface, OpenAI adapter, health,
   configuration, tests, Docker, and CI.
2. **Phase 2 — Multiple providers:** Anthropic and Ollama adapters, provider registry, provider
   selection, and response normalization.
3. **Phase 3 — Multi-tenancy and rate limiting:** team records, hashed API keys, admin key
   lifecycle, authenticated endpoints, and Redis request/token buckets.
4. **Phase 4 — Budget management:** persistent usage records, cost calculation, budget
   reservation/reconciliation, and daily/monthly team spending policies.
5. **Phase 5 — Routing and resilience:** primary/fallback routes, bounded retries, circuit
   breakers, and provider health.
6. **Phase 6 — Observability:** OpenTelemetry traces, Prometheus metrics, and Grafana dashboards.
7. **Phase 7 — Verification and deployment:** resilience tests, load tests, hardening, CI/CD,
   and deployment documentation.
8. **Phase 8 — Evaluation and optimization:** quality evaluation and cost/latency-aware routing.

## Security boundary

Phase 3 introduces client API-key authentication and team quotas, but does not yet implement
spend budgets or provider fallback. Protect the admin token, use TLS at the edge, restrict
database/Redis network access, and keep provider credentials in a secret manager.
See SECURITY.md.

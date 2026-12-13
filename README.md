# LLM Gateway

A production-minded foundation for a multi-provider Large Language Model gateway. The gateway
exposes a normalized chat-completions API and isolates provider-specific SDK code behind a
small adapter interface.

> **Status:** Phase 1 foundation. OpenAI integration, health endpoints, configuration, Docker,
> and automated tests are included. Multi-provider routing, tenant authentication, Redis rate
> limiting, budgets, fallback policies, and observability are planned for later phases.

## Phase 1 capabilities

- FastAPI application with an application factory.
- Provider abstraction designed for additional LLM providers.
- OpenAI chat-completions adapter using the official Python SDK.
- Normalized request, response, and error contracts.
- Liveness and readiness endpoints.
- Environment-based configuration with secret-aware API key handling.
- Unit and API tests that do not require a live provider key.
- Ruff linting and pytest in GitHub Actions.
- Docker image running as a non-root user.

## Architecture

~~~text
Client
  |
  v
FastAPI routes
  |
  v
ChatCompletionService
  |
  v
ChatCompletionProvider interface
  |
  +---- OpenAIProvider (Phase 1)
  |
  +---- AnthropicProvider (planned)
  |
  +---- OllamaProvider (planned)
~~~

The API layer depends on the provider interface rather than directly importing an SDK. This
keeps request handling independent of provider-specific response objects and makes the gateway
straightforward to test with a fake provider.

## Requirements

- Python 3.11 or newer.
- An OpenAI API key for live inference.
- Docker (optional).

## Run locally

1. Create and activate a virtual environment.
2. Install development dependencies:

   ~~~bash
   python -m venv .venv
   source .venv/bin/activate
   # Windows PowerShell: .venv\Scripts\Activate.ps1
   python -m pip install -e ".[dev]"
   ~~~

3. Copy .env.example to .env and set OPENAI_API_KEY.
4. Start the API:

   ~~~bash
   uvicorn app.main:app --reload
   ~~~

The API is available at http://localhost:8000. Interactive API documentation is available at
http://localhost:8000/docs.

## Configuration

| Environment variable | Default | Purpose |
|---|---|---|
| OPENAI_API_KEY | unset | Provider credential; required for live inference and readiness |
| OPENAI_MODEL | gpt-4o-mini | Default model when a request omits model |
| OPENAI_BASE_URL | unset | Optional OpenAI-compatible endpoint |
| PROVIDER_TIMEOUT_SECONDS | 30 | Per-request provider timeout |
| APP_ENV | development | Application environment label |
| LOG_LEVEL | INFO | Python logging level |

The gateway starts without a key so that liveness checks and local development remain possible.
Readiness returns HTTP 503 until the configured provider has credentials. No API key is needed
for the automated test suite.

## API

### Liveness

~~~bash
curl http://localhost:8000/health/live
~~~

### Readiness

~~~bash
curl http://localhost:8000/health/ready
~~~

Readiness checks whether the configured default provider is configured. It does not make a
billable upstream request.

### List configured models

~~~bash
curl http://localhost:8000/v1/models
~~~

### Chat completion

~~~bash
curl http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o-mini",
    "messages": [
      {"role": "user", "content": "Explain the purpose of an LLM gateway in two sentences."}
    ],
    "temperature": 0.2,
    "max_tokens": 120
  }'
~~~

The response follows the familiar chat-completion shape with id, object, created, model,
choices, and token usage. Provider errors are converted into a stable gateway error envelope.

## Tests and linting

~~~bash
python -m pytest
python -m ruff check .
~~~

Tests use a fake provider and do not call OpenAI or incur API charges.

## Docker

Build and run:

~~~bash
docker build -t llm-gateway:phase-1 .
docker run --rm -p 8000:8000 --env-file .env llm-gateway:phase-1
~~~

## Phase roadmap

1. **Phase 1 — Gateway foundation:** FastAPI, provider interface, OpenAI adapter, health,
   configuration, tests, Docker, and CI.
2. **Phase 2 — Multiple providers:** Anthropic and Ollama adapters, provider capability metadata,
   and error normalization.
3. **Phase 3 — Multi-tenancy and rate limiting:** client/team API keys, Redis token bucket,
   request limits, and token quotas.
4. **Phase 4 — Budget management:** persistent usage records, budget reservations, cost
   reconciliation, and team spending policies.
5. **Phase 5 — Routing and resilience:** primary/fallback routes, bounded retries, circuit
   breakers, and provider health.
6. **Phase 6 — Observability:** OpenTelemetry traces, Prometheus metrics, and Grafana dashboards.
7. **Phase 7 — Verification and deployment:** resilience tests, load tests, hardening, CI/CD,
   and deployment documentation.
8. **Phase 8 — Evaluation and optimization:** quality evaluation and cost/latency-aware routing.

## Security boundary

Phase 1 is a development foundation, not a public multi-tenant production service. It does not
yet authenticate callers or enforce per-team quotas. Keep it behind a trusted network until the
authentication and policy phases are complete. See SECURITY.md.

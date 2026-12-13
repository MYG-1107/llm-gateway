# LLM Gateway

A production-minded foundation for a multi-provider Large Language Model gateway. The gateway
exposes a normalized chat-completions API and isolates provider-specific SDK or HTTP code behind
a small asynchronous adapter interface.

> **Status:** Phase 2. OpenAI, Anthropic Claude, and Ollama adapters are available through one
> provider registry and a shared response contract. Multi-tenant authentication, distributed
> rate limiting, budgets, automatic fallback, and observability are planned for later phases.

## Capabilities

- FastAPI application factory and versioned API routes.
- Shared request/response schemas and an asynchronous provider protocol.
- OpenAI integration through the official Python SDK.
- Anthropic integration through the official Python SDK and Messages API.
- Ollama integration through its native local /api/chat endpoint.
- Explicit provider selection per request or an environment-configured default.
- Liveness, readiness, and configured-model discovery endpoints.
- Environment-based configuration and secret-aware API key settings.
- Deterministic tests using fake SDK/HTTP clients; no paid provider request is needed for CI.
- Ruff linting, pytest, Docker support, and GitHub Actions.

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
Provider Registry
  |
  +---- OpenAIProvider ---- OpenAI Python SDK
  |
  +---- AnthropicProvider - Anthropic Python SDK
  |
  +---- OllamaProvider --- HTTPX ---- Ollama /api/chat
~~~

The API layer depends on the provider interface rather than vendor SDK types. Every adapter
converts its upstream response into the same gateway chat-completion schema.

## Requirements

- Python 3.11 or newer.
- An OpenAI API key and/or Anthropic API key for those hosted providers.
- A running Ollama server with the configured model pulled for local inference.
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

3. Copy .env.example to .env. Set credentials for the hosted provider(s) you intend to use.
4. Set DEFAULT_PROVIDER to openai, anthropic, or ollama.
5. Start the API:

   ~~~bash
   uvicorn app.main:app --reload
   ~~~

The API is available at http://localhost:8000. Interactive API documentation is at
http://localhost:8000/docs.

### Using Ollama

Install and start Ollama, then pull the model configured in OLLAMA_MODEL (default llama3.2):

~~~bash
ollama pull llama3.2
~~~

The default endpoint is http://localhost:11434. Change OLLAMA_BASE_URL when Ollama runs on
another host or port. A containerized gateway needs a reachable Ollama hostname; localhost
inside the gateway container refers to that container itself.

## Configuration

| Environment variable | Default | Purpose |
|---|---|---|
| DEFAULT_PROVIDER | openai | Default provider used when a request omits provider |
| PROVIDER_TIMEOUT_SECONDS | 30 | Per-request upstream timeout |
| OPENAI_API_KEY | unset | OpenAI credential |
| OPENAI_MODEL | gpt-4o-mini | Default OpenAI model |
| OPENAI_BASE_URL | unset | Optional OpenAI-compatible API endpoint |
| ANTHROPIC_API_KEY | unset | Anthropic credential |
| ANTHROPIC_MODEL | claude-sonnet-5-5 | Default Claude model |
| ANTHROPIC_MAX_TOKENS | 1024 | Default Claude output-token limit |
| OLLAMA_BASE_URL | http://localhost:11434 | Ollama server endpoint |
| OLLAMA_MODEL | llama3.2 | Default local model |
| APP_ENV | development | Application environment label |
| LOG_LEVEL | INFO | Python logging level |

Hosted providers are listed by /v1/models only when their credentials are configured. Ollama
is listed when its endpoint is configured; this is a configuration check, not a network probe.
The readiness endpoint checks configuration of the selected default provider. It does not send
a billable hosted-provider request or verify that the Ollama daemon is responding.

## API

### Liveness and readiness

~~~bash
curl http://localhost:8000/health/live
curl http://localhost:8000/health/ready
~~~

### List configured provider models

~~~bash
curl http://localhost:8000/v1/models
~~~

### Chat completion using the default provider

~~~bash
curl http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "messages": [
      {"role": "user", "content": "Explain the purpose of an LLM gateway."}
    ],
    "temperature": 0.2,
    "max_tokens": 120
  }'
~~~

### Explicit provider selection

~~~bash
curl http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "anthropic",
    "messages": [
      {"role": "system", "content": "Answer concisely."},
      {"role": "user", "content": "What is a provider adapter?"}
    ],
    "max_tokens": 120
  }'
~~~

Set provider to openai, anthropic, or ollama. If omitted, DEFAULT_PROVIDER is used. The optional
model field overrides that provider's configured default model. All providers return the same
gateway response structure with a normalized assistant message and token usage.

## Tests and linting

~~~bash
python -m pytest
python -m ruff check .
~~~

The test suite uses mocked provider clients and does not call external LLM services or incur
inference charges.

## Docker

~~~bash
docker build -t llm-gateway:phase-2 .
docker run --rm -p 8000:8000 --env-file .env llm-gateway:phase-2
~~~

When using Ollama from Docker, set OLLAMA_BASE_URL to an address reachable from the container.
Do not assume localhost refers to the host machine.

## Phase roadmap

1. **Phase 1 — Gateway foundation:** FastAPI, provider interface, OpenAI adapter, health,
   configuration, tests, Docker, and CI.
2. **Phase 2 — Multiple providers:** Anthropic and Ollama adapters, provider registry, explicit
   provider selection, shared response normalization, and provider-specific tests.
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

This phase is still a development foundation, not a public multi-tenant production service.
Client/team authentication, request authorization, rate limits, and budget enforcement are not
implemented yet. Keep it behind a trusted network until those policy phases are complete.
See SECURITY.md.

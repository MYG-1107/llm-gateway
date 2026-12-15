# LLM Gateway

A multi-provider LLM gateway built with FastAPI. It provides one normalized chat-completions
API for OpenAI, Anthropic Claude, and Ollama, with team API-key authentication, distributed
request/token quotas, persistent usage accounting, and daily/monthly spending budgets.

> **Status:** v1.0.0 release candidate preparation. Phases 1–22 cover the gateway, SDK, distributed controls, observability, deployment runbooks, and release verification. The v1.0.0 tag and production rollout are not created by this pull request. The gateway includes
> provider adapters, team authentication, Redis quotas, budgets, provider failover, circuit breakers,
> observability, streaming, evaluation, distributed routing, structured JSON outputs, and
> provider-neutral tool calling.

## Features

- Typed synchronous and asynchronous Python client SDK with chat completions, model discovery, SSE streaming, structured API errors, and injectable HTTP transports.
- TypeScript / Node.js fetch examples for normal and streamed chat completions.
- Version-locked v1.0.0 release validation, tag/version/changelog consistency checks, and a gated GHCR build that emits SBOM and provenance attestations.

- Shared provider interface for OpenAI, Anthropic, and Ollama.
- Normalized chat-completions endpoint with OpenAI-compatible Server-Sent Events (SSE) streaming.
- Provider-neutral JSON Schema output formatting for OpenAI, Anthropic, and Ollama, including streaming.
- Provider-neutral function tools, assistant tool-call responses, tool-result history, and streamed tool-call deltas for OpenAI, Anthropic, and Ollama.
- Team-scoped idempotency for non-streaming chat completions, with payload conflict detection, replayed successful responses, and bounded response retention.
- Exact provider-neutral response caching in Redis, with team isolation, configurable TTL and entry-size limits, explicit opt-out, zero-cost cache-hit accounting, and fail-open behavior when Redis caching is unavailable.
- Per-team provider and model allowlists, managed through authenticated admin endpoints and enforced across primary and fallback routes before inference.
- Operator-managed per-model context/token ceilings and feature capabilities, combined with team-specific token ceilings and streaming/tool/structured-output/cache permissions.
- Tool definitions and tool-call history are included in request quota and budget estimates; the gateway never executes caller-provided functions.
- Persisted teams and API-key records; only SHA-256 API-key digests are stored. API keys support scoped permissions, per-key quotas, expiry, atomic rotation, and audit history.
- Admin-token-protected team, key, pricing, budget, and usage-report endpoints.
- Atomic Redis Lua token buckets enforce aggregate team quotas and independent per-API-key request/token quotas.
- Configurable USD pricing per million input/output tokens for each provider/model.
- Pre-inference daily and monthly budget reservations.
- Provider-reported token usage reconciliation and reservation refunds.
- Durable request-level usage history with model/provider, tokens, pricing snapshot, cost, status,
  and latency.
- Ordered provider fallback, bounded exponential retries, and per-provider circuit breakers.
- Configurable priority, lowest-estimated-cost, and lowest-observed-latency route ordering.
- Redis-shared provider/model latency and transient-failure EWMAs, with TTL expiry and bounded
  local fallback.
- Dataset-based evaluation with lexical quality signals, provider latency, token usage, and cost
  reports.
- Evaluation CLI requires explicit live-call opt-in, active model prices, and a preflight spend
  ceiling.
- Redis-coordinated circuit state with a single half-open recovery probe across gateway workers.
- Admin-only provider health diagnostics and fallback-aware budget reservations.
- OpenTelemetry request/provider spans with optional OTLP/HTTP export.
- Authenticated Prometheus metrics for HTTP latency, provider attempts, retries, fallbacks,
  token usage, actual cost, rate/budget rejections, and circuit state.
- Docker Compose Prometheus and Grafana services with a provisioned gateway dashboard.
- Production host validation, strong-secret checks, request-body limits, security headers, and
  disabled API docs in production.
- Non-root container, health check, one-shot migration service, private-by-default port bindings,
  and required deployment secrets.
- Dependency auditing, Docker/Compose CI validation, tagged GHCR release workflow, and Dependabot updates.
- Opt-in Locust load scenarios that disable chat traffic unless explicitly enabled.
- Alembic migrations, automated tests, Ruff, and GitHub Actions.

## Release readiness

The project is prepared for a version-matched v1.0.0 release. Read [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md) before tagging. The release workflow verifies that the tag is on main, matches pyproject.toml and the FastAPI version, and has a changelog entry before running the release test suite and publishing the container with SBOM and provenance metadata. No production deployment or v1.0.0 tag is performed automatically by this pull request.

## Client SDK and integrations

The repository includes a typed Python client and TypeScript examples. See [docs/CLIENT_INTEGRATION.md](docs/CLIENT_INTEGRATION.md) for authentication setup, sync/async Python usage, SSE streaming, error handling, idempotency guidance, and Node.js examples. The TypeScript samples use server-side fetch; never place a gateway team key in browser code or a public frontend bundle.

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
  +---- Team + API-Key Rate Limits ----- Redis Lua
  |
  +---- Budget Reservation ------------ PostgreSQL
  |
  +---- Usage and Cost Reconciliation - PostgreSQL
  |
  +---- Provider Circuit Breakers ------ Redis Lua
  +---- Team-Scoped Response Cache ----- Redis TTL
  |
  +---- Traces -------------------------- OpenTelemetry / OTLP
  |
  +---- Metrics ------------------------- Prometheus
  |
  v
Ordered Provider Router
  +---- Primary Provider
  +---- Configured Fallback Providers
  +---- Bounded Retry / Backoff
~~~

## Requirements

- Python 3.11 or newer.
- PostgreSQL 14+ and Redis 6+ for multi-tenant deployment.
- API credentials for the hosted providers being used.
- Ollama and the selected model when using local inference.
- Docker Compose (recommended for local infrastructure).

## Run with Docker Compose

1. Copy .env.example to .env.
2. Set unique values for POSTGRES_PASSWORD, ADMIN_API_TOKEN (at least 32 random characters),
   and GRAFANA_ADMIN_PASSWORD; add provider credentials and current model pricing.
3. For production, set APP_ENV=production and replace ALLOWED_HOSTS with the exact public hostnames.
   Enable HSTS only after HTTPS is enforced by the reverse proxy.
4. Start the stack:

   ~~~bash
   docker compose up --build
   ~~~

Docker Compose starts PostgreSQL, Redis, a one-shot migration service, the gateway, Prometheus,
and Grafana. The migration service applies Alembic changes once before the gateway starts. The API is available at
http://localhost:8000 and its interactive documentation at http://localhost:8000/docs.
Prometheus is available at http://localhost:9090 and Grafana at http://localhost:3000. Set a
strong GRAFANA_ADMIN_PASSWORD before exposing Grafana beyond localhost.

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

The provider field is optional. When omitted, DEFAULT_PROVIDER is tried first, followed by the
ordered FALLBACK_PROVIDERS list. Supported providers are openai, anthropic, and ollama. Supplying
an explicit provider pins the request to that provider and disables cross-provider failover.

Set `"stream": true` to receive OpenAI-compatible Server-Sent Events instead of a single JSON
response. The stream sends assistant text deltas, a final finish reason, provider-reported token
usage, and the `[DONE]` marker. Example:

~~~json
{
  "messages": [{"role": "user", "content": "Explain event-driven systems."}],
  "max_tokens": 256,
  "stream": true
}
~~~

Streaming requests pass through the same authentication, rate-limit, routing, and maximum-route-cost
budget reservation as non-streaming requests. The final usage event settles the reservation using
the provider/model that actually completed the stream. The gateway can retry or fail over only
before it emits the first stream event; after output begins, it reports an interruption instead of
joining partial output from different providers. Client disconnects cancel the upstream stream and
mark the usage request failed. A stream interrupted before final usage cannot be reconciled to an
exact provider token count; the gateway releases its reservation and records the failure.

### Response caching

Non-streaming chat completions with an explicit `temperature: 0` are eligible for exact-response
caching when they do not use function tools, tool-call history, or an Idempotency-Key. Other
sampling settings bypass the cache so stochastic generation behavior is not silently changed. The cache fingerprint includes the
authenticated team, the complete validated request (including model, sampling and output
parameters), the ordered provider/model routes, and the routing strategy. Redis keys are
team-scoped; prompts and raw request bodies are not stored as cache keys.

The default retention window is 300 seconds. Entries larger than
`RESPONSE_CACHE_MAX_BYTES` (default 262144 bytes) are not stored. Configure
`RESPONSE_CACHE_ENABLED`, `RESPONSE_CACHE_TTL_SECONDS`, and
`RESPONSE_CACHE_MAX_BYTES` in the environment. Cache-layer read/write failures are treated as
cache misses and do not block provider inference; the gateway still relies on its existing Redis-
backed request limiter for request-rate enforcement.

Send `Cache-Control: no-store` (or `Cache-Control: no-cache`) or
`X-Cache-Bypass: true` to bypass both cache reads and writes for a request. The gateway returns
`X-LLM-Gateway-Cache` with `HIT`, `MISS`, `BYPASS`, `DISABLED`, or `UNAVAILABLE`
when the header applies. Function-tool requests are never cached because they may cause
application-side effects.

A cache hit still consumes one request-per-minute slot, but reserves no provider tokens and adds
no provider cost or spending-budget usage. It creates a successful usage record with
`cache_hit: true`, the tokens served, and zero actual cost. Cache-hit usage is visible through
the team usage report; dedicated cache hit/miss/error metrics are exposed to Prometheus.
Because cached responses may contain sensitive output, keep Redis private and use
`Cache-Control: no-store` for sensitive or user-specific requests.

### Structured JSON outputs

Pass a `response_format` object with `type: "json_schema"` to request provider-native structured
outputs. The response remains in `choices[0].message.content` as JSON text.

~~~json
{
  "messages": [
    {"role": "user", "content": "Extract a person's name and age from this text: Ada Lovelace, age 36."}
  ],
  "response_format": {
    "type": "json_schema",
    "json_schema": {
      "name": "person_record",
      "description": "A normalized person record.",
      "schema": {
        "type": "object",
        "properties": {
          "name": {"type": "string"},
          "age": {"type": "integer"}
        },
        "required": ["name", "age"],
        "additionalProperties": false
      }
    }
  },
  "max_tokens": 128
}
~~~

The gateway maps this common request to OpenAI's `response_format`, Anthropic's
`output_config.format`, and Ollama's `format` field. The same setting is forwarded for streaming
requests. Provider/model support still matters: Ollama schema adherence depends on the selected
model and runtime, and each provider may reject schema keywords it does not support.

For portable strict mode, the root schema must be an object; every object must set
`additionalProperties: false`; and every declared property must be listed in `required`.
Only local JSON Schema references are accepted. Schema nesting is limited to 32 levels and
2048 nodes. These checks reduce portability surprises but do not guarantee that every possible
JSON Schema keyword is accepted by every provider.

The schema definition is included in prompt token and budget estimates before provider calls.
Final accounting still uses provider-reported token usage. The gateway forwards the schema to
the provider; it does not independently parse or revalidate the model's returned JSON.

For provider-specific model availability and schema keyword limitations, see the official
[OpenAI Structured Outputs guide](https://developers.openai.com/api/docs/guides/structured-outputs),
[Anthropic structured outputs guide](https://platform.claude.com/docs/en/build-with-claude/structured-outputs),
and [Ollama API documentation](https://github.com/ollama/ollama/blob/main/docs/api.md).


## Idempotent chat requests

For non-streaming `POST /v1/chat/completions` requests, clients may supply an
`Idempotency-Key` header to make retries safe:

~~~bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $TEAM_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: order-8f4e5c-model-response" \
  -d '{"messages":[{"role":"user","content":"Summarize this report."}],"max_tokens":256}'
~~~

The key is scoped to the authenticated team. Repeating the same key with the same validated
request payload replays the original successful JSON response and returns
`Idempotency-Replayed: true`; a replay found before admission does not call a provider or create
another usage/budget reservation. A duplicate that races an in-flight request may still count
against requests/minute; any duplicate token reservation is refunded. A different payload with the same unexpired key returns HTTP 409.
A concurrent duplicate whose original request is still pending also returns HTTP 409.

A key associated with a failed or expired in-flight reservation is not automatically re-executed.
Use a new key for a deliberate new attempt. This prevents a retry from silently making a second
provider call when the outcome of the first attempt may be uncertain. After the idempotency
retention window, the key can be used again.

The default retention window is 24 hours and is configurable with
`IDEMPOTENCY_TTL_SECONDS` (60–604800 seconds). Successful responses are stored in the usage
database for replay during that window. The raw key and request body are not stored: only a
SHA-256 key hash and a canonical request fingerprint are persisted. Expired replay payloads and
key hashes are removed opportunistically during subsequent requests for the team.

Idempotency keys are limited to 255 visible ASCII characters. Idempotency is not currently
supported for streaming requests; sending the header with `stream: true` returns HTTP 400.

### Function and tool calling

Send OpenAI-compatible function definitions in `tools`. The gateway translates the definitions,
tool-choice preference, assistant tool-call history, and tool results to each provider's native
format. The gateway returns the model's requested function calls; your application decides
whether each call is allowed, validates its arguments, executes its own implementation, and sends
the result back as a `tool` message.

```json
{
  "messages": [
    {"role": "user", "content": "What is the weather in Oslo?"}
  ],
  "tools": [
    {
      "type": "function",
      "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {
          "type": "object",
          "properties": {"city": {"type": "string"}},
          "required": ["city"],
          "additionalProperties": false
        },
        "strict": true
      }
    }
  ],
  "tool_choice": "auto",
  "max_tokens": 256
}
```

A response that requests a tool uses `choices[0].finish_reason = "tool_calls"` and
`choices[0].message.tool_calls`. Each function call contains an ID, function name, and JSON
arguments encoded as a string. Preserve the assistant tool-call message in the next request and
send each result with its matching `tool_call_id`:

```json
[
  {
    "role": "assistant",
    "content": null,
    "tool_calls": [
      {
        "id": "call_weather_1",
        "type": "function",
        "function": {
          "name": "get_weather",
          "arguments": "{\"city\":\"Oslo\"}"
        }
      }
    ]
  },
  {
    "role": "tool",
    "tool_call_id": "call_weather_1",
    "content": "{\"temperature_c\":6,\"condition\":\"cloudy\"}"
  }
]
```

The supported `tool_choice` values are `auto`, `none`, and `required`, or a named function
choice. Ollama's native chat API does not expose the same forced/named selection controls, so this
gateway rejects `required` and named choices for Ollama rather than silently ignoring them.
Provider/model tool support can still vary; a provider may reject unsupported schemas or
capabilities.

For tool definitions, the gateway limits each request to 32 unique function names and 64 KiB of
combined tool-definition JSON. Function parameter schemas must have an object root, use local
references only, and stay within the same bounded schema-complexity checks as structured outputs.
Strict tool schemas additionally require every object to set `additionalProperties: false` and
require every declared property.

Tool definitions, prior assistant tool-call arguments, and tool results contribute to the
pre-inference token reservation and estimated budget. Final usage and cost are still settled from
the provider-reported token counts. Tool-call streams use the OpenAI-compatible
`delta.tool_calls` structure. Anthropic and Ollama adapters currently emit their normalized tool
call payload in a completed delta event rather than streaming partial JSON argument fragments.

**Security boundary:** the gateway does not execute tools, evaluate submitted code, or call
client-provided URLs. Treat model-generated function arguments as untrusted input. The calling
application must allowlist function names, validate arguments against its own policy, apply
authorization to the current user, enforce timeouts and resource limits, and return only the
result the model is permitted to see. Tool execution may have side effects and must not be
triggered solely because a model requested it.

## Provider routing and resilience

Failover is opt-in. Configure FALLBACK_PROVIDERS as a JSON array of provider names in priority
order. For example:

~~~dotenv
DEFAULT_PROVIDER=openai
FALLBACK_PROVIDERS=["anthropic","ollama"]
PROVIDER_RETRY_ATTEMPTS=1
PROVIDER_RETRY_BASE_SECONDS=0.25
PROVIDER_RETRY_MAX_SECONDS=2
CIRCUIT_BREAKER_FAILURE_THRESHOLD=5
CIRCUIT_BREAKER_RECOVERY_SECONDS=30
~~~

The primary provider uses its configured default model (or a request-supplied model). Each
fallback provider uses its own configured default model. Configure an active model-pricing record
for every provider/model in the route before enabling failover. The gateway fails closed when any
configured route candidate has no active price.

The gateway retries only transient upstream availability and rate-limit failures. It does not
retry invalid requests or provider-configuration/authentication failures. Retries use capped
exponential backoff with jitter. After the configured number of retries is exhausted, the router
moves to the next eligible provider.

Each provider has a circuit breaker with closed, open, and half-open states. Redis stores breaker
state and atomically grants at most one half-open recovery probe across gateway workers. A
successful probe closes the circuit; a transient failure reopens it. When Redis is not injected
(for isolated unit tests), the breaker uses an in-process state store.

The budget reservation covers the highest estimated cost among the configured route candidates.
When a provider succeeds, the usage record stores that provider/model and settles cost using the
saved price snapshot for that exact candidate. Historical prices are not changed by later pricing
updates. An explicit provider in a request bypasses cross-provider fallback, but its circuit
breaker and transient retry policy still apply.

Administrators can inspect provider configuration, circuit state, the active routing strategy, and
shared latency/failure observations for each provider's configured default model. The response
includes sample counts, observation age, and the configured expiry window:

~~~bash
curl http://localhost:8000/admin/v1/provider-health \
  -H "X-Admin-Token: $ADMIN_API_TOKEN"
~~~

### Team provider and model policies

Administrators can restrict each team to an explicit allowlist of providers and/or model IDs.
Use `PATCH /admin/v1/teams/{team_id}/provider-policy` with `X-Admin-Token` to update either
field, and `GET` on the same path to inspect the policy. A `null` value removes that restriction;
an empty array denies all providers/models in that dimension. When a request specifies a
forbidden provider or model, the gateway returns HTTP 403 before quota reservation or inference.
For implicit routing, disallowed primary/fallback candidates are removed before route ordering,
pricing, and response-cache fingerprinting, so failover cannot escape the team's policy.

Example:

~~~bash
curl -X PATCH http://localhost:8000/admin/v1/teams/TEAM_ID/provider-policy \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"allowed_providers":["openai"],"allowed_models":["gpt-4o-mini"]}'
~~~

### Model policies and team usage restrictions

Operators can manage an explicit policy for a provider/model with
`PUT /admin/v1/model-policies`. Policies can enable/disable a model, set prompt, completion,
and combined context token ceilings, and declare support for streaming, tool calling, and
structured outputs. Use `GET /admin/v1/model-policies` to review configured policies.
Models without an explicit policy retain the gateway's existing provider behaviour.

Example model policy:

~~~bash
curl -X PUT http://localhost:8000/admin/v1/model-policies \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"provider":"openai","model":"gpt-4o-mini","is_enabled":true,"max_context_tokens":128000,"max_prompt_tokens":120000,"max_completion_tokens":8192,"supports_streaming":true,"supports_tool_calling":true,"supports_structured_outputs":true}'
~~~

Per-team restrictions are managed with `PATCH /admin/v1/teams/{team_id}/usage-policy`.
The `max_prompt_tokens`, `max_completion_tokens`, and `max_context_tokens` values can be
cleared with `null`. Feature switches control `allow_streaming`, `allow_tool_calling`,
`allow_structured_outputs`, and `allow_response_cache`. New teams default to allowing these
features and have no additional token ceilings unless configured.

~~~bash
curl -X PATCH http://localhost:8000/admin/v1/teams/TEAM_ID/usage-policy \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"max_prompt_tokens":16000,"max_completion_tokens":2048,"max_context_tokens":18000,"allow_streaming":false,"allow_tool_calling":true,"allow_structured_outputs":true,"allow_response_cache":false}'
~~~

Token ceilings are admission safeguards: prompt usage is estimated from the normalized request
and gateway metadata before provider invocation. The estimate is not an exact provider tokenizer;
settled usage reporting continues to use provider-reported token counts. Incompatible fallback
models are filtered before routing, and a request is rejected before inference when no permitted
model can satisfy the limits and requested features.

### Route optimization

Set ROUTING_STRATEGY to one of the following values:

| Strategy | Behaviour |
|---|---|
| priority | Default. Uses DEFAULT_PROVIDER and the configured FALLBACK_PROVIDERS order. |
| lowest_cost | Ranks healthy route candidates by observed transient-failure rate, then estimated request cost using active model prices. |
| lowest_latency | Ranks by circuit health, observed transient-failure EWMA, then successful-completion latency EWMA shared through Redis. Candidates without fresh observations retain configured order behind measured candidates. |

Optimized strategies put closed circuits before half-open circuits and open circuits. For
lowest_cost, a lower observed transient-failure rate is preferred before estimated price. For
lowest_latency, fresh measured candidates remain ahead of unmeasured candidates; within those
groups, lower failure rate and then lower successful-latency EWMA are preferred. Missing or
expired observations do not add a failure penalty. Priority mode always preserves configured order.

The gateway reserves budget for the most expensive configured fallback candidate even when
lowest_cost selects a cheaper primary route. This preserves the existing failover budget-safety
invariant. Cost ordering is based on configured price records and the gateway's UTF-8 prompt-token
estimate; it is not a provider-side quote. Latency and failure observations are shared across
workers through Redis and expire after ROUTING_OBSERVATION_TTL_SECONDS (one hour by default).
When Redis is unavailable, a bounded worker-local cache is used; it is not shared across replicas
and is lost when that worker restarts.

### Dataset-based quality and cost evaluation

The evaluation runner compares provider/model candidates over a JSONL dataset. Each sample must
contain an id, prompt, and at least one scoring field: expected_keywords, expected_phrases,
or reference_answer. Metrics include keyword coverage, phrase coverage, reference-token F1,
latency, token usage, and cost. These lexical scores are heuristic signals, not semantic,
factuality, safety, or human-preference judgments. Review representative outputs separately
before changing production routing decisions.

Use a synthetic, non-sensitive dataset and configure an active price for every candidate first.
Apply database migrations before running the evaluator. Example:

~~~bash
python -m app.evaluation.cli \
  --dataset evaluation/datasets/smoke.jsonl \
  --candidate openai:gpt-4o-mini \
  --max-samples 20 \
  --max-output-tokens 128 \
  --max-estimated-cost-usd 0.25 \
  --output evaluation/reports/compare.json \
  --live
~~~

--live is mandatory before provider calls. The evaluator runs sequentially, checks the total
worst-case estimate against --max-estimated-cost-usd before making calls, and stops scheduling
further samples when reported spend plus the next sample estimate would exceed the cap. An
upstream failure also stops the run because its charge may be unknown. This is a preflight and
stop condition, not a provider-enforced hard billing limit: a single response may still cost more
than estimated. Reports contain sample IDs, scores,
latencies, token counts, and costs, but do not include prompts, references, or model responses.
Do not put personal, confidential, or customer data in evaluation datasets or sample IDs.


## Observability

Phase 6 adds HTTP request spans and explicit spans around each upstream provider
attempt. The provider spans contain provider, configured model, and attempt number attributes;
they never include prompt content, API keys, authorization headers, or team identifiers.

To export traces, configure an OpenTelemetry Protocol (OTLP) over HTTP collector endpoint:

~~~dotenv
OTEL_SERVICE_NAME=llm-gateway
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318/v1/traces
OTEL_TRACE_SAMPLE_RATIO=1.0
# Optional; comma-separated HTTP headers.
OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer your-collector-token
~~~

Leave OTEL_EXPORTER_OTLP_ENDPOINT blank to keep tracing instrumentation enabled without
exporting spans to an external collector. The sample ratio is configurable from 0.0 to 1.0.
For production, set sampling in line with traffic volume and retention requirements.

### Prometheus metrics

The authenticated GET /metrics endpoint exports these metric families:

| Metric family | Purpose |
|---|---|
| `llm_gateway_http_requests_total` | HTTP request counts by method, matched route, and status |
| `llm_gateway_http_request_duration_seconds` | HTTP request latency histogram |
| `llm_gateway_provider_attempts_total` | Calls attempted per upstream provider |
| `llm_gateway_provider_failures_total` | Provider failures by bounded error code |
| `llm_gateway_provider_attempt_duration_seconds` | Upstream provider latency histogram |
| `llm_gateway_provider_retries_total` | Retries after transient upstream failures |
| `llm_gateway_provider_fallbacks_total` | Transitions from primary to fallback providers |
| `llm_gateway_provider_completions_total` | Successful completions by serving provider |
| `llm_gateway_tokens_total` | Provider-reported input/output token totals |
| `llm_gateway_cost_usd_total` | Reconciled actual model cost in USD |
| `llm_gateway_provider_circuit_state` | One-hot closed/open/half-open/unknown circuit state |
| `llm_gateway_rate_limit_rejections_total` | Team rate-limit rejections |
| `llm_gateway_budget_rejections_total` | Team budget rejections |

Metrics intentionally avoid prompt text, model identifiers, API keys, team IDs, and raw paths.
HTTP labels use FastAPI route templates rather than user-supplied URL values. The metrics
endpoint requires `Authorization: Bearer <token>`; METRICS_BEARER_TOKEN is preferred and
ADMIN_API_TOKEN is used as a fallback when a dedicated metrics token is not configured.

Example scrape:

~~~bash
curl http://localhost:8000/metrics \
  -H "Authorization: Bearer $ADMIN_API_TOKEN"
~~~

The Compose Prometheus service scrapes the gateway using the same token and Grafana is
provisioned with the LLM Gateway Overview dashboard. Prometheus and Grafana ports are bound to
127.0.0.1 by default; keep them private or add an authenticated reverse proxy before remote use.
### Service-level objectives and alerting

The Compose Prometheus service loads starter SLO recording rules and alert rules from
deploy/observability/alerts/llm-gateway-slo.yml. The initial availability objective is 99.9%,
measured as HTTP requests that do not return 5xx responses; expected 4xx client responses are
not counted as availability failures. The chat-completion latency objective is a rolling P95
below 10 seconds. These are starting operational targets, not a service guarantee: tune them
against observed traffic, provider behavior, and the deployment's customer commitments.

Prometheus records short- and long-window error ratios, error-budget burn, chat-completion
P95 latency, and per-provider failure ratios. Health-check routes are excluded from the
availability SLI, which has no value when there is no qualifying traffic. Chat-completion duration
includes the full lifetime of streamed responses, so calibrate the latency threshold against expected
response sizes. Alerts cover scrape-target loss, sustained
error-budget burn, elevated chat latency, provider failures, and open provider circuits.
Prometheus evaluates and displays alert state; the Compose stack does not configure an
Alertmanager notification receiver. Configure and test an Alertmanager route for the team's
chosen email, chat, or paging destination before relying on notifications.


## Verification and deployment

Phase 7 adds production guardrails and a deployment runbook. Review
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) before deploying.

- Production mode requires a non-placeholder `ADMIN_API_TOKEN` of at least 32 characters and
  explicit `ALLOWED_HOSTS`. Interactive API documentation is disabled in production.
- The application rejects request bodies larger than `MAX_REQUEST_BODY_BYTES` (1 MiB by default)
  and adds standard security response headers. HSTS is opt-in and should be enabled only after
  HTTPS is enforced at the reverse proxy.
- Docker runs the application as a non-root user. Database migrations run once in a dedicated
  Compose `migrate` service before the gateway starts; they are not executed by each gateway
  replica during startup.
- Compose binds gateway, PostgreSQL, Redis, Prometheus, and Grafana ports to localhost by default.
  Put the gateway behind TLS termination and do not expose internal services to untrusted networks.
- CI runs Ruff, `pip-audit`, migration validation, automated tests, Docker image build, and Compose
  configuration validation. Dependabot proposes dependency updates.
- Pushing a `v*` tag publishes the container to GitHub Container Registry (GHCR).

### Load testing

Install the optional load-test dependencies and start Locust:

~~~bash
python -m pip install -e ".[load]"
locust -f load-tests/locustfile.py --host http://127.0.0.1:8000
~~~

The default profile sends health/readiness requests only. Chat traffic is disabled unless
`LOAD_TEST_ENABLE_CHAT=true` is explicitly set and `LOAD_TEST_API_KEY` is provided. Run chat
load only in staging with a dedicated test team, a low budget, and a low completion-token limit;
upstream inference may incur charges.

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

Each team has aggregate per-minute request/token buckets, and each API key has its own request/token
sub-buckets. Redis evaluates both levels atomically; the team aggregate remains the hard upper bound. Rejected requests receive HTTP 429 and a Retry-After header.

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
| IDEMPOTENCY_TTL_SECONDS | 86400 | Team-scoped successful response replay window (60–604800 seconds) |
| PROVIDER_TIMEOUT_SECONDS | 30 | Provider request timeout |
| OTEL_SERVICE_NAME | llm-gateway | OpenTelemetry service resource name |
| OTEL_EXPORTER_OTLP_ENDPOINT | unset | Optional OTLP/HTTP traces endpoint |
| OTEL_EXPORTER_OTLP_HEADERS | unset | Optional comma-separated OTLP request headers |
| OTEL_TRACE_SAMPLE_RATIO | 1.0 | Root trace sampling ratio from 0.0 to 1.0 |
| METRICS_BEARER_TOKEN | unset | Metrics scrape token; falls back to admin token |
| GRAFANA_ADMIN_PASSWORD | unset | Grafana admin password for the Compose service |
| ALLOWED_HOSTS | ["*"] | Allowed host header values; no wildcard in production |
| MAX_REQUEST_BODY_BYTES | 1048576 | Maximum request body size in bytes |
| HSTS_ENABLED | false | Emit HSTS after HTTPS is enforced at the edge |
| GATEWAY_HOST_BIND | 127.0.0.1 | Host interface for the Compose gateway port |
| GATEWAY_PORT | 8000 | Host port for the Compose gateway |
| FALLBACK_PROVIDERS | [] | Ordered JSON list of fallback providers |
| ROUTING_STRATEGY | priority | priority, lowest_cost, or lowest_latency |
| ROUTING_LATENCY_EWMA_ALPHA | 0.2 | EWMA update weight for successful route latency samples |
| ROUTING_FAILURE_EWMA_ALPHA | 0.2 | EWMA update weight for transient provider failures |
| ROUTING_OBSERVATION_TTL_SECONDS | 3600 | Redis/local observation freshness window (60–86400 seconds) |
| PROVIDER_RETRY_ATTEMPTS | 1 | Retries per provider for transient failures |
| PROVIDER_RETRY_BASE_SECONDS | 0.25 | Initial retry backoff |
| PROVIDER_RETRY_MAX_SECONDS | 2 | Maximum retry backoff |
| CIRCUIT_BREAKER_FAILURE_THRESHOLD | 5 | Transient failures before opening a circuit |
| CIRCUIT_BREAKER_RECOVERY_SECONDS | 30 | Open-circuit recovery interval |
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

## Enterprise API-key governance

API keys can be restricted independently from their parent team's policy. Supported scopes are
`chat:completions`, `chat:stream`, `chat:tools`, and `chat:structured_outputs`. Every chat
completion requires the base completion scope; streaming, tools, and structured JSON output also
require their corresponding scopes. Existing keys are migrated with all four scopes to preserve
their current behavior.

Create a scoped key with optional per-key request/token quotas. Key quotas cannot exceed the
team's current quota ceilings; the aggregate team buckets remain enforced in addition to key
buckets:

~~~bash
curl -X POST http://localhost:8000/admin/v1/teams/TEAM_ID/api-keys \
  -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"backend-service","scopes":["chat:completions"],"requests_per_minute_limit":20,"tokens_per_minute_limit":12000}'
~~~

List safe metadata with `GET /admin/v1/teams/{team_id}/api-keys`, update policy with
`PATCH /admin/v1/api-keys/{api_key_id}/policy`, rotate an active credential with
`POST /admin/v1/api-keys/{api_key_id}/rotate`, or revoke it with the existing
`DELETE /admin/v1/api-keys/{api_key_id}`. Rotation returns the replacement secret once and
revokes the old key in the same database transaction.

Read lifecycle/policy history with
`GET /admin/v1/teams/{team_id}/api-key-audit-events`. Audit metadata never stores plaintext
API keys, key digests, or authorization headers. The current admin-token authentication scheme
identifies the actor as `admin_api_token`; deployments needing individual operator attribution
should place authenticated operator identity at the administrative edge.

## Database migrations

~~~bash
alembic upgrade head
alembic downgrade -1
~~~

Migration 0002 adds team budget fields, model pricing, budget windows, and request-level usage
records. Migration 0003 adds per-route pricing snapshots for fallback-aware cost settlement.
Migration 0004 adds team-scoped idempotency hashes, payload fingerprints, replay expiry, and cached
successful responses. Migration 0005 records cache-hit usage, migration 0006 adds team provider/model allowlists,
migration 0007 adds model capability policies and team usage ceilings, and migration 0008 adds API-key
scopes, per-key quotas, and audit events. PostgreSQL is recommended for multi-instance concurrent budget and idempotency enforcement.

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
5. **Phase 5 — Routing and resilience:** primary/fallback routes, bounded retries, Redis-backed
   circuit breakers, actual-provider billing, and provider health. Implemented.
6. **Phase 6 — Observability:** OpenTelemetry traces, Prometheus metrics, and Grafana dashboards.
   Implemented.
7. **Phase 7 — Verification and deployment:** resilience tests, load tests, hardening, CI/CD,
   and deployment documentation. Implemented.
8. **Phase 8 — Evaluation and optimization:** JSONL evaluation, heuristic quality metrics,
   cost-aware routing, and latency-aware routing. Implemented.
9. **Phase 9 — Distributed routing intelligence:** shared latency/failure telemetry, circuit-aware
   route ordering, stale-observation expiry, and admin diagnostics. Implemented.
10. **Phase 10 — Streaming chat completions:** provider streaming for OpenAI, Anthropic, and
    Ollama; OpenAI-compatible SSE; usage reconciliation and stream-safe failover. Implemented.
11. **Phase 11 — Structured JSON outputs:** provider-neutral JSON Schema requests mapped to native
    OpenAI, Anthropic, and Ollama structured-output APIs, including streaming and schema-aware
    token reservations. Implemented.
12. **Phase 12 — Provider-neutral tool calling:** portable function schemas, provider-native
    tool-call/result history, normalized non-streaming and streaming tool calls, and tool-aware
    request admission estimates. Implemented.
13. **Phase 13 — Idempotent chat requests:** team-scoped Idempotency-Key support, durable
    duplicate-request detection, successful response replay, conflict protection, and bounded
    retention. Implemented.
14. **Phase 14 — Provider-neutral response caching:** exact request fingerprints, team-isolated
    Redis TTL cache, opt-out controls, zero-cost usage accounting, cache metrics, and fail-open
    inference behavior. Implemented.
15. **Phase 15 — Advanced provider governance:** per-team provider/model allowlists, admin policy
    management, and enforcement across primary and fallback route candidates. Implemented.
16. **Phase 16 — Model limits and team usage governance:** provider/model capability policies,
    prompt/completion/context ceilings, and team-level feature permissions. Implemented.
17. **Phase 17 — Enterprise API-key governance:** scoped capabilities, key-level request/token quotas,
    rotation/expiry lifecycle, and administrative audit history. Implemented.
18. **Phase 18 — Security verification and hardening:** regression tests for key scopes, token quotas,
    quota refunds, credential-safe audit output, and a documented threat model. Implemented.
19. **Phase 19 — Advanced observability and SLOs:** Prometheus SLI/SLO recording rules, error-budget
    burn-rate and provider alerts, Grafana SLO panels, and operational guidance. Implemented.
20. **Phase 20 — Performance, scalability, and resilience:** staged Locust workloads, shared Redis
    quota contention tests, concurrent PostgreSQL budget tests, and dependency-failure verification. Implemented.
21. **Phase 21 — Developer experience and integrations:** synchronous/asynchronous Python SDK,
    TypeScript examples, SSE client support, and onboarding documentation. Implemented.
22. **Phase 22 — Production and v1.0.0 release readiness:** tag/version/changelog validation, repeatable
    release testing, SBOM/provenance container publication, pinned-image Compose deployment, and
    production acceptance/rollback procedures. Implemented as release preparation; live production
    acceptance remains environment-specific.

## Performance and resilience verification

Phase 20 adds a staged, health/readiness-first Locust profile and integration tests that exercise
shared Redis quotas through independent limiter clients and concurrent budget reservations against
PostgreSQL. These checks validate important distributed coordination paths, but they are not a
substitute for a measured multi-replica staging deployment or a capacity guarantee. See
[load-tests/README.md](load-tests/README.md) and the performance/resilience section in
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Security boundary

Phase 7 adds deployment guardrails, release automation, and verification. These controls do not
replace a formal security review or environment-specific operational validation. Use TLS at the
edge, keep database/Redis private, maintain tested backups, and store provider credentials in a
secrets manager. See SECURITY.md and docs/DEPLOYMENT.md.

# Changelog

All notable changes to the LLM Gateway are documented here.

## [1.0.0] - 2026-12-15

### Added
- Unified FastAPI gateway for OpenAI, Anthropic, and Ollama with provider-neutral chat, streaming,
  structured outputs, and function-tool transport.
- Team API-key authentication, scoped key governance, per-team and per-key Redis quotas,
  transactional budget reservations, usage accounting, and model/provider policies.
- Provider fallback routing, retry controls, circuit breakers, shared routing telemetry,
  idempotency, and team-scoped response caching.
- Prometheus metrics, Grafana dashboards, OpenTelemetry traces, starter SLO recording and alert rules.
- Redis and PostgreSQL concurrency/resilience integration tests and staged Locust load profiles.
- Typed synchronous/asynchronous Python client, TypeScript/Node.js integration examples, and
  developer onboarding documentation.
- Docker Compose deployment, one-shot migrations, deployment/recovery runbooks, and gated GHCR
  publication with SBOM and provenance metadata.

### Security and operational notes
- The Python SDK does not automatically retry billable requests; use idempotency only for
  supported non-streaming requests.
- Team API keys and provider credentials must remain server-side.
- The initial SLOs are operational targets, not an uptime or latency guarantee.
- Production acceptance still requires environment-specific TLS, secrets, backup/restore,
  alert notification, provider pricing, and staging load/failover validation.

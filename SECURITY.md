# Security Policy

## Current project status

Phase 7 includes team API-key authentication, SHA-256 credential digest storage, admin-token
protection, Redis-backed per-team quotas and circuit breakers, persistent usage/budgets,
authenticated telemetry, production host/secret validation, request-body limits, security
headers, non-root containers, and CI dependency auditing.

These safeguards do not represent a formal penetration test or a certification. Before public
production use, complete an environment-specific threat model, TLS/reverse-proxy review,
secret-management review, backup/restore test, and operational acceptance checklist in
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Reporting a vulnerability

Please do not publish API keys, credentials, personal data, or exploit details in public issues.
Contact the repository owner privately through GitHub to coordinate a responsible report.

## Secret handling

- Store provider credentials, `ADMIN_API_TOKEN`, `METRICS_BEARER_TOKEN`, PostgreSQL credentials,
  Grafana credentials, and issued team API keys in a secrets manager.
- Never commit `.env` files or real credentials.
- Production requires a non-placeholder admin token of at least 32 characters and explicit
  `ALLOWED_HOSTS`; wildcard hosts are rejected.
- Team API keys are shown only once; the database stores SHA-256 digests, not plaintext keys.
- Rotate any credential that may have been exposed and revoke affected team API keys.
- Use TLS at the edge and enable HSTS only after HTTPS is consistently enforced.
- Keep PostgreSQL, Redis, Prometheus, and Grafana on private networks. The Compose example binds
  their host ports to loopback by default.
- Do not log prompts, completions, authorization headers, admin tokens, or provider secrets.
- Metrics scraping requires a bearer token. Telemetry does not use prompts, team IDs, or API keys
  as metric labels.
- Request bodies are size-limited by the gateway; also set appropriate limits at the reverse
  proxy/API ingress.
- Apply database migrations as a single release step before rolling out multiple app replicas.
- Back up PostgreSQL independently and periodically test restores.

## Production configuration

Set `APP_ENV=production`, explicit `ALLOWED_HOSTS`, a strong `ADMIN_API_TOKEN`, and a unique
`GRAFANA_ADMIN_PASSWORD`. Set `HSTS_ENABLED=true` only behind a correctly configured HTTPS
reverse proxy. Interactive API docs are disabled in production mode.

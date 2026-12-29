# Security Policy

## Current security posture

The gateway includes layered safeguards implemented through Phase 17:

- Team API keys are generated as high-entropy credentials. The database stores a SHA-256 digest
  and a display prefix, not the plaintext key. The plaintext key is returned only when it is
  created or rotated.
- Key authentication checks the digest, key status, team status, and optional expiry.
- API keys can be restricted with separate scopes for chat completions, streaming, tool calling,
  and structured outputs.
- Optional per-key request and token limits are enforced together with team-wide limits by one
  atomic Redis Lua operation. A key's configured limits are validated against its team's limits.
- Rotation revokes the old key and creates a replacement with the same scope and quota policy.
- Administrative key lifecycle and policy changes create audit events. Event details are designed
  not to include plaintext credentials or credential digests.
- Administrative requests use a configured token and constant-time comparison. Metrics scraping
  requires bearer authentication.
- Production configuration validates a strong admin token and explicit host allowlists. Request
  bodies are size-limited and security headers are applied by the application.

These controls reduce common risks but do not constitute a formal security audit, penetration
test, certification, or proof of production readiness.

## Threat model

### Assets

- Gateway and provider credentials, including team API keys and the administrative token.
- Team configuration, model/provider permissions, quotas, budgets, and usage records.
- Prompts and completions processed by the gateway and its upstream model providers.
- Database and Redis availability, integrity, and tenant-separated state.
- Operational telemetry and audit history.

### Trust boundaries

1. **Client to ingress:** requests cross an untrusted network before reaching the gateway.
   Terminate TLS at a trusted reverse proxy or ingress, validate hostnames, and enforce request
   size/time limits at both the edge and application.
2. **Gateway to PostgreSQL and Redis:** treat these stores as trusted infrastructure. Keep them
   on private networks, use separate credentials, restrict access, and encrypt backups.
3. **Gateway to model providers:** prompts and relevant request data are sent to the selected
   provider. Review provider retention, regional processing, contractual terms, and data-handling
   settings before sending sensitive information.
4. **Gateway to operators and monitoring:** admin endpoints and metrics can expose operational
   information. Restrict access and avoid placing secrets or high-cardinality tenant identifiers
   in metrics labels.

### Principal threats and controls

| Threat | Current control | Remaining responsibility |
|---|---|---|
| Stolen team API key | Digest-only persistence, one-time secret reveal, expiry, revocation, rotation, and scopes | Store client secrets in a secret manager; rotate compromised keys promptly |
| Unauthorized administrative access | Shared admin token, constant-time comparison, authenticated admin routes | Use a strong unique secret, limit network access, rotate it, and protect it from logs |
| Cross-team access or quota abuse | Key-to-team lookup, team-scoped data access, atomic team and key quota buckets | Run multi-tenant isolation and concurrency tests against the production database/Redis topology |
| Quota bypass through parallel requests | Redis Lua script applies team and key request/token buckets atomically | Validate behavior under realistic multi-replica load and Redis failover |
| Oversized request denial of service | Content-Length and streamed-body limits | Configure matching ingress limits, connection limits, and timeouts |
| Secret leakage through telemetry | Prometheus labels exclude prompts, API keys, and team IDs; audit event details omit key secrets and digests | Review reverse-proxy, application, provider, and platform logs for accidental sensitive data |
| Dependency or image vulnerabilities | CI dependency audit, Dependabot, and container build checks | Review alerts, pin/review deployment artifacts, and rebuild images regularly |
| Data loss or infrastructure compromise | Deployment guidance describes backups and recovery | Configure independent backups, access controls, retention, and tested restoration |

## Known limitations and residual risks

- The administrative API currently uses one shared ADMIN_API_TOKEN. It does not provide individual
  operator identities, role-based administrative permissions, MFA, or human-attributed audit
  events. Audit events currently identify the administrative mechanism as admin_api_token, not
  the individual person who performed the action.
- The repository's automated tests and CI checks are not substitutes for environment-specific
  threat modeling, external penetration testing, or a security review.
- The repository does not prove that a deployment has correctly configured TLS, secrets
  management, network isolation, provider data-retention settings, or backup restoration.
- Production rollout still requires operational acceptance, load testing, incident procedures,
  and recovery exercises.

## Production security checklist

Before exposing a deployment publicly:

- Set APP_ENV=production, a unique strong ADMIN_API_TOKEN, explicit ALLOWED_HOSTS,
  and unique database, Redis, and Grafana credentials.
- Terminate TLS correctly at the trusted ingress. Enable HSTS only after HTTPS is enforced.
- Keep PostgreSQL, Redis, Prometheus, and Grafana private; expose only the intended gateway route.
- Store provider credentials and issued team keys in a secret manager. Never commit real secrets
  or .env files.
- Configure ingress request-size limits, timeouts, connection limits, and rate controls.
- Review upstream providers' privacy, retention, and regional-processing terms.
- Apply migrations as a controlled release step before running multiple application replicas.
- Back up PostgreSQL independently and test restoration into an isolated environment.
- Verify key creation, scoped denials, expiry, rotation, revocation, quotas, audit history, and
  tenant isolation in the target deployment.
- Review CI/dependency alerts and run an environment-specific security assessment.

## Reporting a vulnerability

Do not publish API keys, credentials, personal data, or exploit details in public issues. Contact
the repository owner privately through GitHub to coordinate a responsible report.

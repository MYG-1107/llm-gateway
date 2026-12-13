# Security Policy

## Current project status

Phase 3 implements team API-key authentication, hashed credential storage, admin-token
protection for key lifecycle operations, and Redis-backed per-team request/token quotas.
Spend budgets, provider fallback, and production observability remain planned work. Review the
README security boundary before deploying this project.

## Reporting a vulnerability

Please do not publish API keys, credentials, personal data, or exploit details in public issues.
Contact the repository owner privately through GitHub to coordinate a responsible report.

## Secret handling

- Store provider credentials, ADMIN_API_TOKEN, and issued team API keys in a secrets manager.
- Never commit .env files or real credentials.
- Team API keys are shown only once; the database stores their SHA-256 digests, not plaintext.
- Rotate any credential that may have been exposed and revoke affected team API keys.
- Use TLS for gateway traffic and restrict PostgreSQL/Redis network access.
- Do not log prompts, completions, authorization headers, admin tokens, or provider secrets.
- Do not expose administrative endpoints or the gateway directly to an untrusted network before
  deploying behind appropriate network controls and TLS.

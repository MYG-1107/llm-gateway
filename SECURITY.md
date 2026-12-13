# Security Policy

## Current project status

This repository is being developed in phases. Phase 1 provides the gateway foundation and
provider integration, but does not yet implement client/team API-key authentication,
distributed rate limiting, budget enforcement, or tenant isolation. Do not expose this
initial phase as a public production endpoint.

## Reporting a vulnerability

Please do not publish API keys, credentials, personal data, or exploit details in public issues.
Contact the repository owner privately through GitHub to coordinate a responsible report.

## Secret handling

- Store provider credentials in environment variables or a secrets manager.
- Never commit .env files or real API keys.
- Rotate any credential that may have been exposed.
- Avoid logging prompts, completions, authorization headers, or provider secrets.

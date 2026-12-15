# Deployment Acceptance Tools

These scripts automate repeatable, non-billable checks around a deployment. They do not replace
staging acceptance, backup/restore drills, alert-delivery verification, or a provider-backed chat
test. Neither script sends a model completion request.

## 1. Production preflight

Run this on the deployment host or in the release environment after loading the same environment
values that will be passed to Docker Compose:

~~~bash
python scripts/deployment_preflight.py --env-file .env
~~~

The parser supports simple single-line KEY=VALUE entries and does not execute shell syntax or
expand variables. The operating-system environment takes precedence over values in the file. Keep
the file private (chmod 600 .env) and use your platform's secret manager for production credentials.

The preflight checks:

- APP_ENV=production, explicit ALLOWED_HOSTS, and optional PUBLIC_HOSTNAME consistency;
- strong, non-placeholder admin, PostgreSQL, and Grafana secrets, with no secret reuse;
- PostgreSQL and Redis URLs that do not point to loopback;
- an immutable GATEWAY_IMAGE reference pinned by SHA-256 digest;
- credentials for the selected provider; and
- a dedicated metrics token and HSTS as security recommendations.

Warnings do not block a normal run. Use --strict to make warnings block the release. HSTS should
only be enabled after HTTPS is enforced and validated at the reverse proxy. The tool never prints
secret values or database credentials.

Example with exported variables instead of a file:

~~~bash
python scripts/deployment_preflight.py --strict
~~~

## 2. Post-deployment smoke checks

After the migration and gateway services are running, configure the gateway origin and tokens from
the secret manager, then run:

~~~bash
GATEWAY_BASE_URL=https://gateway.example.com \
METRICS_BEARER_TOKEN="$METRICS_BEARER_TOKEN" \
GATEWAY_TEST_API_KEY="$GATEWAY_TEST_API_KEY" \
python scripts/post_deploy_smoke.py --require-api-key
~~~

The smoke test verifies:

1. /health/live returns status=ok.
2. /health/ready confirms the configured provider, PostgreSQL, and Redis rate limiter are ready.
3. /metrics rejects an unauthenticated request and accepts the configured bearer token.
4. /v1/models rejects an unauthenticated request and, when provided, accepts the dedicated test
   team's gateway API key.

The script prints only HTTP status and check outcomes, not response bodies or credentials. It uses
a bounded request timeout and sends GET requests only. Model discovery is non-billable; chat
completion and SSE are intentionally excluded. Supply a dedicated test-team key and use the
--require-api-key flag for release acceptance.

## 3. What these tools do not certify

A passing preflight and smoke test do not establish:

- TLS certificate validity, DNS correctness, proxy buffering, or external exposure controls;
- a successful provider-backed chat or end-to-end SSE session;
- backup retention, restore integrity, or achieved recovery point/time;
- Alertmanager notification delivery or on-call acknowledgement;
- multi-replica load capacity, instance failover, or managed database/Redis failover; or
- provider pricing, account quotas, or hard spend enforcement.

Complete the environment-specific items in docs/RELEASE_CHECKLIST.md before publishing a
production release.

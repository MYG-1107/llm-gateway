# Deployment and Operations Runbook

This runbook describes a controlled Docker Compose deployment for the LLM Gateway. It is not
a substitute for a threat model, managed secrets, a TLS reverse proxy, database backups, or
provider-specific operational review.

## 1. Prepare the host and secrets

Use a supported Linux host with Docker Engine and the Docker Compose v2 plugin. Keep the host
patched and restrict SSH and administrative access.

Create the deployment environment file:

~~~bash
cp .env.example .env
~~~

Set unique, randomly generated values for:

- `POSTGRES_PASSWORD`
- `ADMIN_API_TOKEN` (at least 32 random characters)
- `GRAFANA_ADMIN_PASSWORD`
- `METRICS_BEARER_TOKEN` (optional; otherwise the admin token protects metrics)

For production, also set:

~~~dotenv
APP_ENV=production
ALLOWED_HOSTS=["gateway.example.com","gateway","127.0.0.1"]
HEALTHCHECK_HOST=gateway
HSTS_ENABLED=true
GATEWAY_HOST_BIND=127.0.0.1
GATEWAY_PORT=8000
~~~

Include the public hostname served by the TLS reverse proxy and the internal `gateway`/loopback aliases used by the container health check and Prometheus scrape. Do not use `*` in production.
Enable HSTS only after HTTPS is enforced at the edge for the hostname and its subdomains.
Keep `.env` out of source control and restrict its file permissions:

~~~bash
chmod 600 .env
~~~

Store long-lived credentials in a secrets manager where the hosting platform supports one.
Rotate example values before the first production launch.

## 2. Validate and start the stack

Render the Compose configuration before applying it:

~~~bash
docker compose config --quiet
~~~

For a local source build, keep GATEWAY_IMAGE=llm-gateway:local and build the stack:

~~~bash
docker compose up --build -d
docker compose ps
docker compose logs --tail=100 migrate gateway
~~~

For a tagged deployment, set GATEWAY_IMAGE to the exact GHCR image digest recorded for the
release (not a floating latest tag):

~~~dotenv
GATEWAY_IMAGE=ghcr.io/myg-1107/llm-gateway@sha256:REPLACE_WITH_VERIFIED_DIGEST
~~~

Authenticate to GHCR if the package is private, then pull and start without rebuilding source on
the production host:

~~~bash
docker compose pull migrate gateway
docker compose up --no-build --pull never -d
docker compose ps
docker compose logs --tail=100 migrate gateway
~~~

The `migrate` one-shot service applies Alembic migrations before the gateway starts. The gateway
container itself runs Uvicorn only; it does not race other replicas by applying schema changes at
every application startup. For multi-replica deployments, run the migration job once per release
before rolling out application replicas.

The gateway, Prometheus, Grafana, PostgreSQL, and Redis ports are bound to loopback by default.
Put the gateway behind a TLS reverse proxy and keep database, Redis, Prometheus, and Grafana
private. Do not expose Grafana or Prometheus directly to the public internet.
For streaming chat completions, configure the reverse proxy to disable response buffering
for the gateway route and allow long-lived HTTP responses. Verify that idle/read timeouts exceed
the expected provider generation time. Do not enable proxy retries for an already-started SSE
response; the application owns provider failover before the first emitted stream event.
Structured JSON output schemas are part of chat request bodies. The gateway includes
their serialized size in input-token and budget estimates and applies the same request-body limit
used for other payloads. Treat client-supplied schemas as untrusted input and keep them within the
documented schema complexity limits.

## 3. Verify the deployment

Run the automated non-billable deployment checks described in [docs/OPERATIONS_ACCEPTANCE.md](OPERATIONS_ACCEPTANCE.md): the production preflight validates configuration before Compose is applied, and the post-deployment smoke test verifies health, metrics authentication, and team-key model discovery without issuing a model completion request.


Check the application liveness and readiness endpoints from the host:

~~~bash
curl --fail http://127.0.0.1:8000/health/live
curl --fail http://127.0.0.1:8000/health/ready
~~~

Readiness requires the configured primary provider, database, and Redis rate limiter to be ready.
It does not issue a billable LLM request.

Check the authenticated metrics endpoint:

~~~bash
curl --fail http://127.0.0.1:8000/metrics \
  -H "Authorization: Bearer $ADMIN_API_TOKEN"
~~~

Open Grafana through a private tunnel or local host access. Confirm the Prometheus data source is
healthy and the LLM Gateway Overview dashboard receives samples.

### SLOs and alert evaluation

Prometheus loads the SLI/SLO recording rules and gateway alert rules from
deploy/observability/alerts/llm-gateway-slo.yml. The initial availability SLO is 99.9% of
recorded HTTP requests without a 5xx response; 4xx responses are treated as expected client
outcomes. The initial chat-completion latency objective is a rolling P95 below 10 seconds.
These are example operational targets and must be adjusted to the service's measured baseline
and agreed customer commitments.

The Grafana dashboard includes availability, error-budget burn, chat P95 latency, and provider
failure-ratio panels. Health-check routes are excluded from the request availability SLI, and the
SLI shows no value when there is no qualifying traffic. Chat-completion duration includes the full
lifetime of streamed responses, so calibrate the latency target against expected generation sizes.
In Prometheus, inspect Status > Rules and Alerts to confirm rule groups are loaded and evaluate as expected. The Compose configuration does not include an Alertmanager
receiver. Configure an Alertmanager deployment and a tested notification route (email, chat, or
paging) before treating Prometheus alert states as delivered incident notifications.


## 4. Release and rollback

CI validates lint, migrations, tests, dependency vulnerabilities, Docker build, and Compose
configuration for every pull request. Pushing a SemVer tag such as v1.0.0 runs the release gate.
The tag must be an ancestor of main, match both the Python package and FastAPI application versions,
and have a dated changelog entry. The workflow reruns the Python/Redis/PostgreSQL checks and
TypeScript type-check before publishing the GHCR image with SBOM and provenance metadata. See
docs/RELEASE_CHECKLIST.md for tag, digest-pinning, deployment, verification, and rollback procedures.

For a production release:

1. Review the pull request and its successful CI checks.
2. Back up PostgreSQL and verify that the backup is restorable.
3. Publish and record the immutable image digest for the release.
4. Apply database migrations once with the release image.
5. Roll out the gateway image and verify readiness, logs, metrics, and provider health.
6. Keep the prior image digest available for application rollback. Restore the previous GATEWAY_IMAGE digest and repeat the pull/up commands only after reviewing schema compatibility.

Database migrations are not automatically reversed during rollback. Check migration compatibility
before rolling back application code; take a fresh backup before any destructive schema action.

## 5. Database backup and recovery

The Compose named volume is persistence, not a backup. Configure scheduled PostgreSQL backups
outside the host and use retention appropriate to the service's recovery objectives. Encrypt
backups, restrict backup credentials, and periodically restore into an isolated environment.
Document recovery point and recovery time objectives before production use.

Do not assume the Redis volume is a durable source of truth for rate-limit, circuit-breaker, or
routing-observation state. Redis state can be rebuilt; persistent customer, key, budget, and usage
data lives in PostgreSQL and requires independent backup protection. Provider/model routing
observations contain only EWMA latency, transient-failure rate, counts, and timestamps; they expire
automatically according to ROUTING_OBSERVATION_TTL_SECONDS (one hour by default). Model names are
hashed in observation keys, and prompts, responses, API keys, and team identifiers are not stored.

## 6. Safe load and resilience testing

Install the optional load-test dependencies:

~~~bash
python -m pip install -e ".[load]"
~~~

Start a local stack and run the staged health/readiness workload first:

~~~bash
docker compose up --build -d
mkdir -p artifacts
locust -f load-tests/locustfile.py --headless \
  --host http://127.0.0.1:8000 \
  --csv artifacts/gateway-health
~~~

The default staged profile increases from 1 to 5, 10, and 20 virtual users over approximately
four minutes. It exercises liveness and readiness only; readiness checks the database and Redis.
Locust reports request throughput, failures, and latency percentiles. Keep the raw CSV files with
the tested commit SHA, machine size, Docker resource limits, and environment notes so results can
be compared meaningfully. Start with this profile, inspect resource use and error rates, then
increase stages deliberately rather than treating the sample user counts as a capacity target.

Chat-completion load is disabled by default. Enabling it requires all of the following:

- `LOAD_TEST_ENABLE_CHAT=true`
- `LOAD_TEST_TARGET_ENV=local` or `staging`
- `LOAD_TEST_API_KEY` set to a dedicated test key
- `LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS=true`

Chat load can incur provider charges or consume local inference capacity. Use a dedicated test
team with low token limits and a strict budget, a short run window, and a known model price.
Never run chat load against production or use customer credentials. A local Ollama-backed stack
is preferred when validating request-path behavior without hosted-provider charges.

### Distributed and dependency-resilience checks

The Redis integration suite creates multiple independent Redis clients and limiter instances that
share one key namespace. It verifies that concurrent requests across those instances cannot exceed
the same team and per-key token buckets. The PostgreSQL integration test concurrently attempts
budget reservations against one team and verifies the team's locked budget ceiling is not exceeded.
CI runs these against Redis and PostgreSQL service containers; the ordinary unit suite continues to
use isolated SQLite fixtures.

The stock Compose gateway service publishes a fixed host port, so it is not intended to be scaled
directly with `docker compose up --scale gateway=N`. For a real multi-replica capacity exercise,
deploy multiple gateway instances behind a load balancer or use an orchestrator, point every
replica at the same PostgreSQL and Redis services, run migrations once per release, and keep
Prometheus/Grafana private. Exercise instance restart, Redis unavailability, PostgreSQL
unavailability, and recovery in an isolated staging environment. The automated tests verify
coordination and expected degradation policies; they do not simulate a full production failover
or certify a particular replica count.

## 7. Incident checks

- **Gateway not ready:** inspect `docker compose logs gateway`, PostgreSQL readiness, Redis
  connectivity, allowed hosts, and provider credentials.
- **Budget or rate-limit rejections:** inspect the team configuration and corresponding Prometheus
  counters. Do not raise limits without an owner-approved cost decision.
- **Provider fallback spikes:** inspect provider attempt failures, latency, circuit state, and the
  protected `/admin/v1/provider-health` endpoint.
- **Telemetry missing:** check OTLP endpoint/network configuration, Prometheus target health,
  scrape-token agreement, and Grafana's Prometheus data source.
- **Migration failed:** do not start new gateway replicas until the schema state and migration
  logs have been reviewed.

## 8. Production acceptance checklist

- [ ] Production secrets are unique, strong, and stored outside version control.
- [ ] `APP_ENV=production` and `ALLOWED_HOSTS` lists only the deployed hostnames.
- [ ] TLS is enforced at the reverse proxy; HSTS is enabled only after TLS validation.
- [ ] Administrative and metrics endpoints are not publicly exposed.
- [ ] PostgreSQL backup, restore, and retention checks are complete.
- [ ] Migration is a single release step before application rollout.
- [ ] Provider/model prices and team budgets are verified.
- [ ] The configured routing strategy and health-first optimization order are understood.
- [ ] Redis is available for shared latency/failure observations; local fallback data is worker-local and ephemeral.
- [ ] Any live evaluation uses synthetic data, active prices, an explicit `--live` flag, and a reviewed spend ceiling.
- [ ] Health checks, alerts, traces, metrics, and Grafana dashboards have been tested.
- [ ] Load testing was run against a staging environment with an explicit budget.
- [ ] The deployed image is pinned by digest and the release SBOM/provenance are retained.
- [ ] The release tag, package version, FastAPI version, and changelog entry match.

# v1.0.0 Release and Production Acceptance Checklist

This checklist is the operator gate for a production release. A successful GitHub workflow proves
that the tagged source passed its automated checks; it does not prove that a particular production
environment, provider account, database, backup process, or load balancer is ready.

## 1. Before creating the release tag

- [ ] Merge the release-readiness pull request into main.
- [ ] Confirm the post-merge CI run passed on Python 3.11 and 3.13.
- [ ] Confirm the commit to be released is present on main.
- [ ] Confirm pyproject.toml, app/main.py, and the dated CHANGELOG.md heading all use 1.0.0.
- [ ] Review open Dependabot/security alerts and the latest dependency audit.
- [ ] Review every Alembic migration for forward compatibility and rollback implications.
- [ ] Verify that model/provider identifiers and prices are current for the actual provider accounts.
- [ ] Confirm default quotas, budgets, retention, request size, timeouts, and route policies have owners.
- [ ] Complete an isolated staging deployment using the same topology and proxy configuration intended for production.
- [ ] Exercise non-streaming chat, SSE streaming, authentication failures, quota and budget rejections, key rotation/revocation, provider failover, and circuit recovery.
- [ ] Complete a staging load test with a dedicated team, explicit spend ceiling, and saved results.
- [ ] Run a PostgreSQL backup and restore drill in an isolated environment and record achieved recovery point/time.
- [ ] Configure and test alert notifications; Prometheus alert state alone is not a delivered notification.
- [ ] Run `python scripts/deployment_preflight.py --env-file .env --strict` against the production configuration.
- [ ] Run `python scripts/post_deploy_smoke.py --require-api-key` with a dedicated test-team API key after deployment.
- [ ] Confirm TLS, allowed hosts, administrative endpoint restrictions, secret storage, and log redaction.

## 2. Create the tag

From the reviewed commit already merged into main:

~~~bash
git checkout main
git pull --ff-only
python scripts/validate_release.py --tag v1.0.0
git tag v1.0.0
git push origin v1.0.0
~~~

The release workflow rejects tags that do not use stable vMAJOR.MINOR.PATCH SemVer, do not match
the Python package version and FastAPI application version, have no dated changelog heading, or
point to a commit that is not reachable from main.

Do not reuse or move an existing release tag. Correct the source and create a new patch version
when a tag has already been published.

## 3. Confirm release automation

The tag starts the release workflow. Publication only begins after the release verification job
passes the Python tests against PostgreSQL and Redis, Ruff, pip-audit, migration validation, and
TypeScript type-checking.

The publish job creates the version tag, the source commit tag, and the stable latest tag for a
non-prerelease SemVer tag. It also emits an SBOM and BuildKit provenance metadata. Retain the
workflow run, source commit, published digest, and generated attestations with the release record.

## 4. Deploy an immutable image

Do not deploy the floating latest tag. Obtain the published image digest from the successful
release workflow and set GATEWAY_IMAGE to that immutable digest in the production environment file:

~~~dotenv
GATEWAY_IMAGE=ghcr.io/myg-1107/llm-gateway@sha256:REPLACE_WITH_VERIFIED_DIGEST
~~~

Then:

~~~bash
docker compose config --quiet
docker compose pull migrate gateway
docker compose up --no-build --pull never -d
docker compose ps
docker compose logs --tail=100 migrate gateway
~~~

Run database migrations once before accepting traffic. Keep the prior image digest recorded for
rollback. Never put provider keys, team keys, or admin secrets in the image or repository.

## 5. Post-deployment smoke checks

- [ ] Liveness and readiness return success through the intended network path.
- [ ] Authenticated model discovery returns only models allowed for the test team.
- [ ] One low-cost, budget-limited synthetic chat request succeeds against the selected provider.
- [ ] SSE streaming completes through the production reverse proxy without buffering or timeout.
- [ ] An invalid key is rejected; a scoped key is limited to its allowed capabilities.
- [ ] Prometheus scrapes metrics and Grafana displays current samples.
- [ ] An intentionally triggered low-severity test alert reaches the configured notification route.
- [ ] Logs and traces do not expose prompts, API keys, bearer tokens, or customer identifiers.
- [ ] Error rate, latency, provider failures, database pool, and Redis health remain within reviewed limits.
- [ ] The on-call owner acknowledges the release and knows the rollback image digest.

## 6. Rollback

If the application release must be rolled back, restore the previously recorded immutable GATEWAY_IMAGE
digest, pull the same migration/application image, and recreate the services using the deployment
commands above. Do not automatically downgrade the database. First determine whether the new
migration is backward compatible with the old application version; use a database restore only
under an approved recovery procedure.

## 7. Items that remain environment-specific

The repository cannot prove these controls without deployment access and a real target environment:
- production TLS and DNS configuration;
- secret-manager policies and rotation;
- backup retention and a witnessed restore;
- managed database/Redis availability and failover behavior;
- Alertmanager delivery to real operators;
- provider account limits, pricing, and billing;
- measured multi-replica throughput and recovery under production-like load.

A release workflow passing is necessary, but these acceptance items must be completed before
claiming that a production rollout is certified.

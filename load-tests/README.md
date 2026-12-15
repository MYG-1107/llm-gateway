# Gateway load-test profile

The repository includes a conservative staged Locust profile for local and staging capacity
baselines. The default workload sends only liveness and readiness requests. It does not send chat
prompts to a model provider and does not require a team API key.

## Run a health/readiness baseline

Start the application stack using a local or isolated staging environment:

~~~bash
docker compose up --build -d
python -m pip install -e ".[load]"
mkdir -p artifacts
locust -f load-tests/locustfile.py --headless \
  --host http://127.0.0.1:8000 \
  --csv artifacts/gateway-health
~~~

The built-in shape runs approximately four stages: 1 user, 5 users, 10 users, and 20 users.
It collects Locust throughput, failures, and response-time percentiles. Results are only
comparable when the tested commit, target environment, machine resources, provider configuration,
and test duration are recorded alongside the CSV output.

## Optional chat traffic

Chat traffic is disabled unless explicitly enabled. To enable it, all four safeguards are required:

~~~bash
export LOAD_TEST_ENABLE_CHAT=true
export LOAD_TEST_TARGET_ENV=staging
export LOAD_TEST_API_KEY='dedicated-staging-test-key'
export LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS=true
~~~

Set `LOAD_TEST_TARGET_ENV=local` for an isolated local gateway instead. The script refuses
production or any other target environment, refuses a missing key, and refuses to load chat
traffic without the explicit provider-cost acknowledgement. These checks reduce accidental use;
they cannot determine whether a staging deployment is configured to call a paid hosted provider.
Use a low-budget test team, low RPM/TPM caps, small completion limits, and a short run window.
Never use customer keys, production credentials, or production endpoints.

## Interpreting results

Record at least:

- Throughput (requests/second) and total completed requests.
- Failure count and HTTP status distribution.
- Median, P95, and P99 response time for each named route.
- Gateway, PostgreSQL, and Redis CPU/memory during the run.
- Prometheus HTTP/provider latency, error-budget, and provider-failure signals.
- The tested commit SHA, machine type, container limits, and Locust user stages.

Increase concurrency in small increments. Stop when failures rise, P95/P99 latency becomes
unacceptable, or database/Redis resource saturation appears. Do not infer model inference
capacity from a health-only run.

## Multi-replica interpretation

The integration suite creates several independent Redis client/limiter instances sharing a
namespace, then contends on the same team/key buckets concurrently. This validates the shared
Redis atomicity contract used by separate gateway workers. The PostgreSQL integration test
creates concurrent sessions and verifies the row-locked team budget cap.

Those tests do not replace a deployed multi-replica exercise. The standard Compose gateway
service binds a fixed host port and should not be scaled directly. For an actual horizontal test,
place multiple replicas behind a load balancer/orchestrator, share PostgreSQL and Redis, run
migrations once, and test replica restarts and dependency recovery from an isolated staging
environment.

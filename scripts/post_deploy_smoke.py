"""Run non-billable HTTP acceptance checks against a deployed gateway."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class HttpResult:
    """Minimal HTTP response metadata; response bodies are never printed."""

    status: int
    content_type: str
    body: bytes = b""
    error: str = ""


@dataclass(frozen=True)
class SmokeCheck:
    """One operator-facing post-deployment check."""

    name: str
    level: str
    detail: str


def request_http(url: str, headers: dict[str, str], timeout: float) -> HttpResult:
    """Issue a GET request and retain only status, content type, and bounded body bytes."""
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read(256 * 1024)
            return HttpResult(
                status=response.status,
                content_type=response.headers.get("Content-Type", ""),
                body=body,
            )
    except HTTPError as exc:
        return HttpResult(status=exc.code, content_type=exc.headers.get("Content-Type", ""))
    except (URLError, TimeoutError, OSError) as exc:
        return HttpResult(status=0, content_type="", error=type(exc).__name__)


def run_smoke_checks(
    base_url: str,
    metrics_token: str,
    api_key: str = "",
    *,
    require_api_key: bool = False,
    timeout: float = 5.0,
    request_func=request_http,
) -> list[SmokeCheck]:
    """Check probes, protected metrics, and authenticated model discovery."""
    results: list[SmokeCheck] = []

    def add(name: str, passed: bool | None, detail: str) -> None:
        level = "pass" if passed is True else "warning" if passed is None else "error"
        results.append(SmokeCheck(name, level, detail))

    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        add(
            "BASE_URL",
            False,
            "Base URL must be an HTTP(S) origin without a path, query, or fragment.",
        )
        return results
    base = base_url.rstrip("/")

    def get(path: str, headers: dict[str, str] | None = None) -> HttpResult:
        try:
            return request_func(f"{base}{path}", headers or {}, timeout)
        except Exception as exc:
            return HttpResult(status=0, content_type="", error=type(exc).__name__)

    live = get("/health/live")
    live_ok = live.status == 200
    if not live.error:
        try:
            live_json = json.loads(live.body)
            live_ok = live_ok and live_json.get("status") == "ok"
        except (json.JSONDecodeError, AttributeError):
            live_ok = False
    add(
        "LIVENESS",
        live_ok,
        "Liveness endpoint returned status=ok."
        if live_ok
        else f"Expected HTTP 200 with status=ok; received HTTP {live.status}.",
    )

    ready = get("/health/ready")
    ready_ok = ready.status == 200
    if not ready.error:
        try:
            ready_json = json.loads(ready.body)
            ready_ok = (
                ready_ok
                and ready_json.get("status") == "ready"
                and ready_json.get("database") == "ready"
                and ready_json.get("rate_limiter") == "ready"
            )
        except (json.JSONDecodeError, AttributeError):
            ready_ok = False
    add(
        "READINESS",
        ready_ok,
        "Database, Redis rate limiter, and provider readiness passed."
        if ready_ok
        else f"Expected HTTP 200 with ready dependencies; received HTTP {ready.status}.",
    )

    metrics_unauth = get("/metrics")
    metrics_unauth_ok = metrics_unauth.status == 401
    add(
        "METRICS_UNAUTHENTICATED",
        metrics_unauth_ok,
        "Metrics endpoint rejects requests without a bearer token."
        if metrics_unauth_ok
        else f"Expected HTTP 401 without credentials; received HTTP {metrics_unauth.status}.",
    )

    if not metrics_token.strip():
        add("METRICS_AUTHENTICATED", False, "Set METRICS_BEARER_TOKEN or ADMIN_API_TOKEN.")
    else:
        metrics = get("/metrics", {"Authorization": f"Bearer {metrics_token}"})
        metrics_ok = metrics.status == 200 and "text/plain" in metrics.content_type.lower()
        add(
            "METRICS_AUTHENTICATED",
            metrics_ok,
            "Metrics endpoint accepted the configured bearer token."
            if metrics_ok
            else f"Expected HTTP 200 Prometheus text; received HTTP {metrics.status}.",
        )

    models_unauth = get("/v1/models")
    models_unauth_ok = models_unauth.status == 401
    add(
        "MODEL_DISCOVERY_UNAUTHENTICATED",
        models_unauth_ok,
        "Model discovery rejects requests without a gateway API key."
        if models_unauth_ok
        else f"Expected HTTP 401 without credentials; received HTTP {models_unauth.status}.",
    )

    if api_key.strip():
        models = get("/v1/models", {"Authorization": f"Bearer {api_key}"})
        models_ok = models.status == 200
        if models_ok:
            try:
                payload = json.loads(models.body)
                models_ok = isinstance(payload.get("data"), list)
            except (json.JSONDecodeError, AttributeError):
                models_ok = False
        add(
            "MODEL_DISCOVERY_AUTHENTICATED",
            models_ok,
            "Test team API key can discover its allowed models."
            if models_ok
            else f"Expected HTTP 200 with a data list; received HTTP {models.status}.",
        )
    elif require_api_key:
        add(
            "MODEL_DISCOVERY_AUTHENTICATED",
            False,
            "Set GATEWAY_TEST_API_KEY for authenticated model discovery.",
        )
    else:
        add(
            "MODEL_DISCOVERY_AUTHENTICATED",
            None,
            "Skipped; set GATEWAY_TEST_API_KEY to verify team-key authentication.",
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=os.environ.get("GATEWAY_BASE_URL", "http://127.0.0.1:8000"),
        help="Gateway origin; defaults to GATEWAY_BASE_URL or localhost.",
    )
    parser.add_argument(
        "--require-api-key",
        action="store_true",
        help="Fail unless authenticated model discovery is checked with GATEWAY_TEST_API_KEY.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Per-request timeout in seconds (default: 5).",
    )
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero.")

    metrics_token = os.environ.get("METRICS_BEARER_TOKEN", "").strip()
    if not metrics_token:
        metrics_token = os.environ.get("ADMIN_API_TOKEN", "").strip()
    api_key = os.environ.get("GATEWAY_TEST_API_KEY", "").strip()

    results = run_smoke_checks(
        args.base_url,
        metrics_token,
        api_key,
        require_api_key=args.require_api_key,
        timeout=args.timeout,
    )
    for result in results:
        print(f"{result.level.upper():5}  {result.name}: {result.detail}")

    failures = sum(result.level == "error" for result in results)
    warnings = sum(result.level == "warning" for result in results)
    print(
        f"\nSmoke checks: {len(results) - failures - warnings} passed, "
        f"{failures} failed, {warnings} warnings."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

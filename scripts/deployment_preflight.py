"""Validate production deployment configuration without exposing secret values."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PLACEHOLDER_MARKERS = (
    "replace-", "replace_with", "change-", "example-", "your-", "dev_password",
)
IMAGE_DIGEST_PATTERN = re.compile(r"^[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64}$")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class CheckResult:
    """One non-sensitive deployment preflight result."""

    name: str
    level: str
    detail: str


def parse_env_file(path: Path) -> dict[str, str]:
    """Read simple single-line KEY=VALUE entries; never evaluate shell syntax."""
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"Invalid environment entry on line {line_number}.")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if not key or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"Invalid environment variable name on line {line_number}.")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def _is_safe_secret(value: str, minimum_length: int) -> bool:
    lowered = value.strip().lower()
    normalized = value.strip()
    return (
        len(normalized) >= minimum_length
        and len(set(normalized)) >= min(12, minimum_length // 2)
        and not any(marker in lowered for marker in PLACEHOLDER_MARKERS)
    )


def _validate_service_url(
    name: str,
    value: str,
    allowed_schemes: set[str],
) -> tuple[bool, str]:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
    except ValueError:
        return False, f"{name} is not a valid URL."
    if parsed.scheme not in allowed_schemes or not hostname:
        return False, f"{name} must use one of: {', '.join(sorted(allowed_schemes))}."
    if hostname.lower() in LOCAL_HOSTS:
        return False, f"{name} must not point to a loopback host in production."
    return True, f"{name} has a production-compatible scheme and host."


def run_preflight(environment: dict[str, str]) -> list[CheckResult]:
    """Evaluate production release prerequisites using the supplied environment."""
    results: list[CheckResult] = []

    def add(name: str, passed: bool, detail: str, level: str = "error") -> None:
        results.append(CheckResult(name, "pass" if passed else level, detail))

    add(
        "APP_ENV",
        environment.get("APP_ENV", "").strip().lower() == "production",
        "APP_ENV must be set to production.",
    )

    admin_token = environment.get("ADMIN_API_TOKEN", "")
    admin_ok = _is_safe_secret(admin_token, 32)
    add(
        "ADMIN_API_TOKEN",
        admin_ok,
        "Admin token is strong and non-placeholder."
        if admin_ok
        else "ADMIN_API_TOKEN must be a non-placeholder secret of at least 32 characters.",
    )

    for variable in ("POSTGRES_PASSWORD", "GRAFANA_ADMIN_PASSWORD"):
        value = environment.get(variable, "")
        valid = _is_safe_secret(value, 24)
        add(
            variable,
            valid,
            f"{variable} is configured."
            if valid
            else f"{variable} must be a non-placeholder secret of at least 24 characters.",
        )

    raw_hosts = environment.get("ALLOWED_HOSTS", "")
    try:
        hosts = json.loads(raw_hosts)
        hosts_valid = (
            isinstance(hosts, list)
            and bool(hosts)
            and all(
                isinstance(host, str)
                and host.strip()
                and "*" not in host
                and "/" not in host
                and "://" not in host
                for host in hosts
            )
        )
    except (json.JSONDecodeError, TypeError):
        hosts = []
        hosts_valid = False
    add(
        "ALLOWED_HOSTS",
        hosts_valid,
        "ALLOWED_HOSTS is an explicit JSON list without wildcard entries."
        if hosts_valid
        else "ALLOWED_HOSTS must be a non-empty JSON list of explicit hostnames.",
    )

    public_hostname = environment.get("PUBLIC_HOSTNAME", "").strip().lower()
    if public_hostname:
        included = any(
            isinstance(host, str) and host.strip().lower() == public_hostname
            for host in hosts
        )
        add(
            "PUBLIC_HOSTNAME",
            included,
            "PUBLIC_HOSTNAME is present in ALLOWED_HOSTS."
            if included
            else "PUBLIC_HOSTNAME must be included in ALLOWED_HOSTS.",
        )

    database_ok, database_detail = _validate_service_url(
        "DATABASE_URL",
        environment.get("DATABASE_URL", ""),
        {"postgresql", "postgresql+asyncpg"},
    )
    add("DATABASE_URL", database_ok, database_detail)

    redis_ok, redis_detail = _validate_service_url(
        "REDIS_URL",
        environment.get("REDIS_URL", ""),
        {"redis", "rediss"},
    )
    add("REDIS_URL", redis_ok, redis_detail)

    image = environment.get("GATEWAY_IMAGE", "").strip()
    image_ok = bool(IMAGE_DIGEST_PATTERN.fullmatch(image))
    add(
        "GATEWAY_IMAGE",
        image_ok,
        "Gateway image is pinned to a SHA-256 digest."
        if image_ok
        else "GATEWAY_IMAGE must use an immutable @sha256:<64 lowercase hex> reference.",
    )

    provider = environment.get("DEFAULT_PROVIDER", "openai").strip().lower()
    provider_variables = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
    if provider in provider_variables:
        variable = provider_variables[provider]
        configured = bool(environment.get(variable, "").strip())
        add(
            variable,
            configured,
            f"Credential for the selected {provider} provider is configured."
            if configured
            else f"{variable} is required for the selected provider.",
        )
    elif provider == "ollama":
        ollama_ok, ollama_detail = _validate_service_url(
            "OLLAMA_BASE_URL",
            environment.get("OLLAMA_BASE_URL", ""),
            {"http", "https"},
        )
        add("OLLAMA_BASE_URL", ollama_ok, ollama_detail)
    else:
        add("DEFAULT_PROVIDER", False, "DEFAULT_PROVIDER must be openai, anthropic, or ollama.")

    metrics_token = environment.get("METRICS_BEARER_TOKEN", "").strip()
    if not metrics_token:
        add(
            "METRICS_BEARER_TOKEN",
            False,
            (
                "A dedicated metrics token is recommended; the application "
                "falls back to ADMIN_API_TOKEN."
            ),
            level="warning",
        )
    else:
        metrics_ok = _is_safe_secret(metrics_token, 32) and metrics_token != admin_token
        add(
            "METRICS_BEARER_TOKEN",
            metrics_ok,
            "Dedicated metrics token is strong and differs from the admin token."
            if metrics_ok
            else (
                "METRICS_BEARER_TOKEN must be a non-placeholder secret of at least "
                "32 characters and differ from ADMIN_API_TOKEN."
            ),
        )

    if environment.get("HSTS_ENABLED", "").strip().lower() != "true":
        add(
            "HSTS_ENABLED",
            False,
            "Enable HSTS only after HTTPS is enforced and validated at the reverse proxy.",
            level="warning",
        )
    else:
        add("HSTS_ENABLED", True, "HSTS is enabled.")

    secret_names = ["ADMIN_API_TOKEN", "POSTGRES_PASSWORD", "GRAFANA_ADMIN_PASSWORD"]
    if metrics_token:
        secret_names.append("METRICS_BEARER_TOKEN")
    secret_values = [
        environment.get(name, "").strip()
        for name in secret_names
        if environment.get(name, "").strip()
    ]
    unique_secrets = len(secret_values) == len(set(secret_values))
    add(
        "SECRET_SEPARATION",
        unique_secrets,
        "Configured administrative, database, Grafana, and metrics secrets are distinct."
        if unique_secrets
        else "Administrative, database, Grafana, and metrics secrets must not be reused.",
    )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--env-file",
        type=Path,
        help="Optional simple KEY=VALUE environment file; values are never shell-evaluated.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as failures.",
    )
    args = parser.parse_args()

    environment: dict[str, str] = {}
    extra_results: list[CheckResult] = []
    if args.env_file:
        if not args.env_file.is_file():
            parser.error(f"Environment file does not exist: {args.env_file}")
        try:
            environment.update(parse_env_file(args.env_file))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        if os.name == "posix":
            mode = stat.S_IMODE(args.env_file.stat().st_mode)
            if mode & 0o077:
                extra_results.append(
                    CheckResult(
                        "ENV_FILE_PERMISSIONS",
                        "warning",
                        "Restrict the environment file with chmod 600.",
                    )
                )

    environment.update(os.environ)
    results = run_preflight(environment) + extra_results
    for result in results:
        print(f"{result.level.upper():5}  {result.name}: {result.detail}")

    failures = sum(result.level == "error" for result in results)
    warnings = sum(result.level == "warning" for result in results)
    print(
        f"\nPreflight: {len(results) - failures - warnings} passed, "
        f"{failures} failed, {warnings} warnings."
    )
    return 1 if failures or (args.strict and warnings) else 0


if __name__ == "__main__":
    raise SystemExit(main())

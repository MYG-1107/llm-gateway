"""Docker, Compose, and deployment automation configuration tests."""

from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def test_compose_migrations_run_once_before_gateway_startup() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    assert services["migrate"]["command"] == ["alembic", "upgrade", "head"]
    assert (
        services["gateway"]["depends_on"]["migrate"]["condition"]
        == "service_completed_successfully"
    )
    assert "POSTGRES_PASSWORD:?" in services["migrate"]["environment"]["DATABASE_URL"]
    assert "POSTGRES_PASSWORD:?" in services["gateway"]["environment"]["DATABASE_URL"]


def test_compose_services_do_not_use_insecure_password_fallbacks() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    postgres_password = compose["services"]["postgres"]["environment"]["POSTGRES_PASSWORD"]
    grafana_password = compose["services"]["grafana"]["environment"][
        "GF_SECURITY_ADMIN_PASSWORD"
    ]

    assert ":?" in postgres_password
    assert ":?" in grafana_password
    assert "change-this-password" not in grafana_password


def test_prometheus_scrape_uses_bearer_authentication() -> None:
    config = yaml.safe_load(
        (ROOT / "deploy/observability/prometheus.yml").read_text(encoding="utf-8")
    )
    target = config["scrape_configs"][0]

    assert target["metrics_path"] == "/metrics"
    assert target["authorization"]["type"] == "Bearer"
    assert target["authorization"]["credentials"] == "${METRICS_BEARER_TOKEN}"


def test_release_workflow_publishes_tagged_container_images() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-container.yml").read_text(encoding="utf-8")
    )

    assert workflow["jobs"]["publish"]["permissions"]["packages"] == "write"
    assert any("docker/build-push-action" in step.get("uses", "")
               for step in workflow["jobs"]["publish"]["steps"])


def test_container_runs_as_non_root_with_healthcheck_and_no_startup_migration() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "USER 10001:10001" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "alembic upgrade head" not in dockerfile
    assert "exec uvicorn" in dockerfile

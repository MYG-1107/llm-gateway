"""Tests for the optional Locust load profile and its safety defaults."""

import runpy
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]
LOCUSTFILE = ROOT / "load-tests" / "locustfile.py"


def test_default_locust_profile_is_health_only_and_staged(monkeypatch) -> None:
    monkeypatch.delenv("LOAD_TEST_ENABLE_CHAT", raising=False)
    monkeypatch.delenv("LOAD_TEST_TARGET_ENV", raising=False)
    monkeypatch.delenv("LOAD_TEST_API_KEY", raising=False)
    monkeypatch.delenv("LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS", raising=False)

    profile = runpy.run_path(str(LOCUSTFILE))
    assert profile["CHAT_ENABLED"] is False
    assert not hasattr(profile["GatewayUser"], "chat_completion")

    shape = profile["GatewayLoadShape"]()
    expected = [
        (0, (1, 1)),
        (30, (5, 1)),
        (90, (10, 2)),
        (150, (20, 2)),
        (210, None),
    ]
    for run_time, expected_result in expected:
        monkeypatch.setattr(shape, "get_run_time", lambda value=run_time: value)
        assert shape.tick() == expected_result


def test_locust_refuses_chat_load_for_production_target(monkeypatch) -> None:
    monkeypatch.setenv("LOAD_TEST_ENABLE_CHAT", "true")
    monkeypatch.setenv("LOAD_TEST_TARGET_ENV", "production")
    monkeypatch.setenv("LOAD_TEST_API_KEY", "dedicated-test-key")
    monkeypatch.setenv("LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS", "true")

    with pytest.raises(RuntimeError, match="local or staging"):
        runpy.run_path(str(LOCUSTFILE))


def test_locust_requires_explicit_provider_cost_acknowledgement(monkeypatch) -> None:
    monkeypatch.setenv("LOAD_TEST_ENABLE_CHAT", "true")
    monkeypatch.setenv("LOAD_TEST_TARGET_ENV", "staging")
    monkeypatch.setenv("LOAD_TEST_API_KEY", "dedicated-test-key")
    monkeypatch.setenv("LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS", "false")

    with pytest.raises(RuntimeError, match="ACKNOWLEDGE_PROVIDER_COSTS"):
        runpy.run_path(str(LOCUSTFILE))

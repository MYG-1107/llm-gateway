"""Static tests for the optional Locust load profile and safety defaults.

Keep Locust/gevent out of the pytest process so the async database and Redis integration
tests run with their normal asyncio event loop and socket implementations.
"""

import ast
from pathlib import Path


ROOT = Path(__file__).parents[1]
LOCUSTFILE = ROOT / "load-tests" / "locustfile.py"


def _load_tree() -> ast.Module:
    return ast.parse(LOCUSTFILE.read_text(encoding="utf-8"))


def test_default_locust_profile_is_health_only_and_staged() -> None:
    tree = _load_tree()
    source = LOCUSTFILE.read_text(encoding="utf-8")

    assert 'os.getenv("LOAD_TEST_ENABLE_CHAT", "false")' in source
    user_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "GatewayUser"
    )
    chat_guard = next(
        node for node in user_class.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "CHAT_ENABLED"
    )
    assert any(
        isinstance(node, ast.FunctionDef) and node.name == "chat_completion"
        for node in chat_guard.body
    )
    assert "liveness" in {
        node.name for node in user_class.body if isinstance(node, ast.FunctionDef)
    }
    assert "readiness" in {
        node.name for node in user_class.body if isinstance(node, ast.FunctionDef)
    }

    shape_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "GatewayLoadShape"
    )
    stages_assignment = next(
        node for node in shape_class.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "stages"
            for target in node.targets
        )
    )
    assert ast.literal_eval(stages_assignment.value) == [
        {"duration": 30, "users": 1, "spawn_rate": 1},
        {"duration": 90, "users": 5, "spawn_rate": 1},
        {"duration": 150, "users": 10, "spawn_rate": 2},
        {"duration": 210, "users": 20, "spawn_rate": 2},
    ]
    assert any(
        isinstance(node, ast.FunctionDef) and node.name == "tick"
        for node in shape_class.body
    )


def test_chat_load_requires_non_production_target_key_and_cost_acknowledgement() -> None:
    tree = _load_tree()
    chat_guard = next(
        node for node in tree.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "CHAT_ENABLED"
    )
    guard_conditions = [
        ast.unparse(node.test)
        for node in chat_guard.body
        if isinstance(node, ast.If)
    ]
    assert any(
        "TARGET_ENV" in condition
        and "local" in condition
        and "staging" in condition
        for condition in guard_conditions
    )
    assert any("API_KEY" in condition for condition in guard_conditions)
    assert any("COST_ACKNOWLEDGED" in condition for condition in guard_conditions)
    assert "LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS" in LOCUSTFILE.read_text(
        encoding="utf-8"
    )

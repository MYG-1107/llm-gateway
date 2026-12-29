"""Staged Locust workload for gateway health, readiness, and opt-in chat traffic.

The default workload never calls a model provider. Chat load requires an explicit non-production
target, a dedicated API key, and acknowledgement that hosted providers may charge for requests.
"""

import os

from locust import HttpUser, LoadTestShape, between, task


CHAT_ENABLED = os.getenv("LOAD_TEST_ENABLE_CHAT", "false").strip().lower() == "true"
TARGET_ENV = os.getenv("LOAD_TEST_TARGET_ENV", "").strip().lower()
API_KEY = os.getenv("LOAD_TEST_API_KEY", "").strip()
MODEL = os.getenv("LOAD_TEST_MODEL", "").strip()
COST_ACKNOWLEDGED = (
    os.getenv("LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS", "false").strip().lower() == "true"
)

if CHAT_ENABLED:
    if TARGET_ENV not in {"local", "staging"}:
        raise RuntimeError(
            "Chat load is permitted only with LOAD_TEST_TARGET_ENV=local or staging."
        )
    if not API_KEY:
        raise RuntimeError("LOAD_TEST_API_KEY is required when chat load is enabled.")
    if not COST_ACKNOWLEDGED:
        raise RuntimeError(
            "Set LOAD_TEST_ACKNOWLEDGE_PROVIDER_COSTS=true after reviewing provider costs."
        )


class GatewayUser(HttpUser):
    wait_time = between(0.2, 0.8)

    @task(4)
    def liveness(self) -> None:
        self.client.get("/health/live", name="/health/live")

    @task(2)
    def readiness(self) -> None:
        self.client.get("/health/ready", name="/health/ready")

    if CHAT_ENABLED:

        @task(1)
        def chat_completion(self) -> None:
            payload = {
                "messages": [
                    {
                        "role": "user",
                        "content": "Reply with the single word: ready",
                    }
                ],
                "max_tokens": 8,
            }
            if MODEL:
                payload["model"] = MODEL

            self.client.post(
                "/v1/chat/completions",
                name="/v1/chat/completions",
                headers={"Authorization": f"Bearer {API_KEY}"},
                json=payload,
            )


class GatewayLoadShape(LoadTestShape):
    """A conservative ramp profile for repeatable local/staging baseline runs."""

    stages = [
        {"duration": 30, "users": 1, "spawn_rate": 1},
        {"duration": 90, "users": 5, "spawn_rate": 1},
        {"duration": 150, "users": 10, "spawn_rate": 2},
        {"duration": 210, "users": 20, "spawn_rate": 2},
    ]

    def tick(self) -> tuple[int, float] | None:
        run_time = self.get_run_time()
        for stage in self.stages:
            if run_time < stage["duration"]:
                return stage["users"], stage["spawn_rate"]
        return None

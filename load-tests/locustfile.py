"""Opt-in Locust scenarios for gateway health and chat traffic.

Chat traffic is disabled unless LOAD_TEST_ENABLE_CHAT=true. Use a staging gateway,
a dedicated test team, low token limits, and an explicit budget before enabling it.
"""

import os

from locust import HttpUser, between, task


class GatewayUser(HttpUser):
    wait_time = between(0.5, 1.5)

    def on_start(self) -> None:
        self.api_key = os.getenv("LOAD_TEST_API_KEY", "")
        self.model = os.getenv("LOAD_TEST_MODEL", "")
        self.enable_chat = os.getenv("LOAD_TEST_ENABLE_CHAT", "false").lower() == "true"

    @task(4)
    def liveness(self) -> None:
        self.client.get("/health/live", name="/health/live")

    @task(2)
    def readiness(self) -> None:
        self.client.get("/health/ready", name="/health/ready")

    if os.getenv("LOAD_TEST_ENABLE_CHAT", "false").lower() == "true":

        @task(1)
        def chat_completion(self) -> None:
            if not self.api_key:
                return
            payload = {
                "messages": [
                    {
                        "role": "user",
                        "content": "Reply with the single word: ready",
                    }
                ],
                "max_tokens": 8,
            }
            if self.model:
                payload["model"] = self.model

            self.client.post(
                "/v1/chat/completions",
                name="/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )

"""Ollama adapter tests using a fake async HTTP client."""

import asyncio

from app.config import Settings
from app.providers.ollama import OllamaProvider
from app.schemas import ChatCompletionRequest, ChatMessage


class FakeResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {
            "model": "llama-test",
            "created_at": "2026-12-13T10:00:00Z",
            "message": {"role": "assistant", "content": "Local model response"},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 11,
            "eval_count": 6,
        }


class FakeHttpClient:
    def __init__(self) -> None:
        self.path = None
        self.payload = None
        self.closed = False

    async def post(self, path: str, json: dict) -> FakeResponse:
        self.path = path
        self.payload = json
        return FakeResponse()

    async def aclose(self) -> None:
        self.closed = True


def test_ollama_provider_normalizes_native_chat_response() -> None:
    settings = Settings(
        _env_file=None,
        ollama_base_url="http://localhost:11434",
        ollama_model="llama-test",
    )
    provider = OllamaProvider(settings)
    fake_client = FakeHttpClient()
    provider._client = fake_client

    request = ChatCompletionRequest(
        messages=[ChatMessage(role="user", content="Hello")],
        temperature=0.3,
        max_tokens=64,
    )
    response = asyncio.run(provider.complete(request))

    assert fake_client.path == "/api/chat"
    assert fake_client.payload["stream"] is False
    assert fake_client.payload["options"] == {
        "temperature": 0.3,
        "num_predict": 64,
    }
    assert response.model == "llama-test"
    assert response.choices[0].message.content == "Local model response"
    assert response.usage.total_tokens == 17


def test_ollama_provider_closes_http_client() -> None:
    settings = Settings(_env_file=None)
    provider = OllamaProvider(settings)
    fake_client = FakeHttpClient()
    provider._client = fake_client

    asyncio.run(provider.aclose())

    assert fake_client.closed is True

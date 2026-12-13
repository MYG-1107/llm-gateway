"""Ollama adapter tests using a fake async HTTP client."""

import asyncio
import json

from app.config import Settings
from app.providers.ollama import OllamaProvider
from app.schemas import ChatCompletionRequest, ChatMessage
from tests.structured_output_support import STRUCTURED_RESPONSE_FORMAT, STRUCTURED_SCHEMA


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
        response_format=STRUCTURED_RESPONSE_FORMAT,
    )
    response = asyncio.run(provider.complete(request))

    assert fake_client.path == "/api/chat"
    assert fake_client.payload["stream"] is False
    assert fake_client.payload["options"] == {
        "temperature": 0.3,
        "num_predict": 64,
    }
    assert fake_client.payload["format"] == STRUCTURED_SCHEMA
    assert response.model == "llama-test"
    assert response.choices[0].message.content == "Local model response"
    assert response.usage.total_tokens == 17


def test_ollama_provider_streams_native_ndjson_events() -> None:
    settings = Settings(
        _env_file=None,
        ollama_base_url="http://localhost:11434",
        ollama_model="llama-test",
    )
    provider = OllamaProvider(settings)

    class StreamingResponse:
        def __init__(self) -> None:
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            self.closed = True

        def raise_for_status(self) -> None:
            return None

        async def aiter_lines(self):
            yield json.dumps({
                "model": "llama-test",
                "message": {"content": "Local "},
                "done": False,
            })
            yield json.dumps({
                "model": "llama-test",
                "message": {"content": "stream"},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 7,
                "eval_count": 4,
            })

    class FakeStreamingClient:
        def __init__(self) -> None:
            self.method = None
            self.path = None
            self.payload = None
            self.response = StreamingResponse()

        def stream(self, method: str, path: str, json: dict):
            self.method = method
            self.path = path
            self.payload = json
            return self.response

    fake_client = FakeStreamingClient()
    provider._client = fake_client
    request = ChatCompletionRequest(
        messages=[ChatMessage(role="user", content="Hello")],
        max_tokens=20,
        response_format=STRUCTURED_RESPONSE_FORMAT,
    )

    async def collect():
        return [event async for event in provider.stream(request)]

    events = asyncio.run(collect())
    assert fake_client.method == "POST"
    assert fake_client.path == "/api/chat"
    assert fake_client.payload["stream"] is True
    assert fake_client.payload["format"] == STRUCTURED_SCHEMA
    assert [event.content for event in events if event.content] == ["Local ", "stream"]
    assert events[-1].finish_reason == "stop"
    assert events[-1].usage is not None
    assert events[-1].usage.total_tokens == 11
    assert fake_client.response.closed is True


def test_ollama_provider_closes_http_client() -> None:
    settings = Settings(_env_file=None)
    provider = OllamaProvider(settings)
    fake_client = FakeHttpClient()
    provider._client = fake_client

    asyncio.run(provider.aclose())

    assert fake_client.closed is True

"""OpenAI adapter tests using mocked SDK responses."""

import asyncio
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.providers.errors import ProviderConfigurationError
from app.providers.openai import OpenAIProvider
from app.schemas import ChatCompletionRequest, ChatMessage
from tests.structured_output_support import STRUCTURED_RESPONSE_FORMAT


def test_openai_provider_requires_credentials() -> None:
    settings = Settings(_env_file=None, openai_api_key=None)
    provider = OpenAIProvider(settings)
    request = ChatCompletionRequest(messages=[ChatMessage(role="user", content="Hello")])

    with pytest.raises(ProviderConfigurationError):
        asyncio.run(provider.complete(request))


def test_openai_provider_streams_deltas_and_final_usage() -> None:
    settings = Settings(
        _env_file=None,
        openai_api_key="test-key",
        openai_model="configured-model",
    )
    provider = OpenAIProvider(settings)

    class FakeStream:
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self):
            yield SimpleNamespace(
                id="chatcmpl-stream",
                created=1_735_689_600,
                model="configured-model",
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content="Hello "),
                        finish_reason=None,
                    )
                ],
                usage=None,
            )
            yield SimpleNamespace(
                id="chatcmpl-stream",
                created=1_735_689_600,
                model="configured-model",
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content="world"),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=4,
                    completion_tokens=2,
                    total_tokens=6,
                ),
            )

        async def close(self) -> None:
            self.closed = True

    class FakeCompletions:
        def __init__(self) -> None:
            self.payload = None
            self.stream = FakeStream()

        async def create(self, **kwargs):
            self.payload = kwargs
            return self.stream

    completions = FakeCompletions()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    request = ChatCompletionRequest(
        messages=[ChatMessage(role="user", content="Hello")],
        max_tokens=24,
        response_format=STRUCTURED_RESPONSE_FORMAT,
    )

    async def collect():
        return [event async for event in provider.stream(request)]

    events = asyncio.run(collect())
    assert completions.payload["stream"] is True
    assert completions.payload["stream_options"] == {"include_usage": True}
    assert completions.payload["response_format"] == STRUCTURED_RESPONSE_FORMAT
    assert [event.content for event in events if event.content] == ["Hello ", "world"]
    assert events[-1].finish_reason == "stop"
    assert events[-1].usage is not None
    assert events[-1].usage.total_tokens == 6
    assert completions.stream.closed is True


def test_openai_provider_normalizes_sdk_response_without_network() -> None:
    settings = Settings(
        _env_file=None,
        openai_api_key="test-key",
        openai_model="configured-model",
    )
    provider = OpenAIProvider(settings)

    class FakeCompletions:
        received_payload = None

        async def create(self, **kwargs):
            self.received_payload = kwargs
            return SimpleNamespace(
                id="chatcmpl-mocked",
                created=1_735_689_600,
                model="configured-model",
                choices=[
                    SimpleNamespace(
                        index=0,
                        message=SimpleNamespace(content="Mocked provider response"),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=12,
                    completion_tokens=7,
                    total_tokens=19,
                ),
            )

    completions = FakeCompletions()
    provider._client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )

    request = ChatCompletionRequest(
        messages=[ChatMessage(role="user", content="Hello")],
        max_tokens=40,
        response_format=STRUCTURED_RESPONSE_FORMAT,
    )
    response = asyncio.run(provider.complete(request))

    assert completions.received_payload["model"] == "configured-model"
    assert completions.received_payload["max_tokens"] == 40
    assert completions.received_payload["response_format"] == STRUCTURED_RESPONSE_FORMAT
    assert response.id == "chatcmpl-mocked"
    assert response.choices[0].message.content == "Mocked provider response"
    assert response.usage.total_tokens == 19

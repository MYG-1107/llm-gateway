"""Anthropic adapter tests using a mocked async SDK client."""

import asyncio
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.providers.anthropic import AnthropicProvider
from app.providers.errors import ProviderConfigurationError
from app.schemas import ChatCompletionRequest, ChatMessage
from tests.structured_output_support import STRUCTURED_SCHEMA, STRUCTURED_RESPONSE_FORMAT


def test_anthropic_provider_requires_credentials() -> None:
    settings = Settings(_env_file=None, anthropic_api_key=None)
    provider = AnthropicProvider(settings)
    request = ChatCompletionRequest(messages=[ChatMessage(role="user", content="Hello")])

    with pytest.raises(ProviderConfigurationError):
        asyncio.run(provider.complete(request))


def test_anthropic_provider_streams_text_and_final_message_usage() -> None:
    settings = Settings(
        _env_file=None,
        anthropic_api_key="test-key",
        anthropic_model="claude-test-model",
    )
    provider = AnthropicProvider(settings)

    class FakeMessageStream:
        def __init__(self) -> None:
            async def text_events():
                yield "Hello "
                yield "Claude"
            self.text_stream = text_events()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_final_message(self):
            return SimpleNamespace(
                id="msg-stream",
                model="claude-test-model",
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=5, output_tokens=3),
            )

    class FakeMessages:
        def __init__(self) -> None:
            self.payload = None
            self.stream_manager = FakeMessageStream()

        def stream(self, **kwargs):
            self.payload = kwargs
            return self.stream_manager

    messages = FakeMessages()
    provider._client = SimpleNamespace(messages=messages)
    request = ChatCompletionRequest(
        messages=[
            ChatMessage(role="system", content="Be helpful."),
            ChatMessage(role="user", content="Hello"),
        ],
        max_tokens=64,
        response_format=STRUCTURED_RESPONSE_FORMAT,
    )

    async def collect():
        return [event async for event in provider.stream(request)]

    events = asyncio.run(collect())
    assert messages.payload["system"] == "Be helpful."
    assert messages.payload["max_tokens"] == 64
    assert messages.payload["extra_body"]["output_config"]["format"] == {
        "type": "json_schema",
        "schema": {
            **STRUCTURED_SCHEMA,
            "description": "A normalized person record.",
        },
    }
    assert [event.content for event in events if event.content] == ["Hello ", "Claude"]
    assert events[-1].finish_reason == "end_turn"
    assert events[-1].usage is not None
    assert events[-1].usage.total_tokens == 8
    assert events[-1].response_id == "msg-stream"


def test_anthropic_provider_normalizes_message_and_usage() -> None:
    settings = Settings(
        _env_file=None,
        anthropic_api_key="test-key",
        anthropic_model="claude-test-model",
        anthropic_max_tokens=777,
    )
    provider = AnthropicProvider(settings)

    class FakeMessages:
        received_payload = None

        async def create(self, **kwargs):
            self.received_payload = kwargs
            return SimpleNamespace(
                id="msg-mocked",
                model="claude-test-model",
                content=[
                    SimpleNamespace(type="text", text="Claude test response"),
                    SimpleNamespace(type="tool_use"),
                ],
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=15, output_tokens=9),
            )

    messages = FakeMessages()
    provider._client = SimpleNamespace(messages=messages)

    request = ChatCompletionRequest(
        messages=[
            ChatMessage(role="system", content="Be concise."),
            ChatMessage(role="user", content="Hello"),
        ],
        temperature=0.1,
        response_format=STRUCTURED_RESPONSE_FORMAT,
    )
    response = asyncio.run(provider.complete(request))

    assert messages.received_payload["system"] == "Be concise."
    assert messages.received_payload["messages"] == [{"role": "user", "content": "Hello"}]
    assert messages.received_payload["max_tokens"] == 777
    assert messages.received_payload["extra_body"]["output_config"]["format"] == {
        "type": "json_schema",
        "schema": {
            **STRUCTURED_SCHEMA,
            "description": "A normalized person record.",
        },
    }
    assert response.id == "msg-mocked"
    assert response.choices[0].message.content == "Claude test response"
    assert response.usage.total_tokens == 24

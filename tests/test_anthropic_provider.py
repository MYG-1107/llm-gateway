"""Anthropic adapter tests using a mocked async SDK client."""

import asyncio
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.providers.anthropic import AnthropicProvider
from app.providers.errors import ProviderConfigurationError
from app.schemas import ChatCompletionRequest, ChatMessage


def test_anthropic_provider_requires_credentials() -> None:
    settings = Settings(_env_file=None, anthropic_api_key=None)
    provider = AnthropicProvider(settings)
    request = ChatCompletionRequest(messages=[ChatMessage(role="user", content="Hello")])

    with pytest.raises(ProviderConfigurationError):
        asyncio.run(provider.complete(request))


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
    )
    response = asyncio.run(provider.complete(request))

    assert messages.received_payload["system"] == "Be concise."
    assert messages.received_payload["messages"] == [{"role": "user", "content": "Hello"}]
    assert messages.received_payload["max_tokens"] == 777
    assert response.id == "msg-mocked"
    assert response.choices[0].message.content == "Claude test response"
    assert response.usage.total_tokens == 24

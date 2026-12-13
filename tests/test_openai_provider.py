"""OpenAI adapter tests using mocked SDK responses."""

import asyncio
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.providers.errors import ProviderConfigurationError
from app.providers.openai import OpenAIProvider
from app.schemas import ChatCompletionRequest, ChatMessage


def test_openai_provider_requires_credentials() -> None:
    settings = Settings(_env_file=None, openai_api_key=None)
    provider = OpenAIProvider(settings)
    request = ChatCompletionRequest(messages=[ChatMessage(role="user", content="Hello")])

    with pytest.raises(ProviderConfigurationError):
        asyncio.run(provider.complete(request))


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
    )
    response = asyncio.run(provider.complete(request))

    assert completions.received_payload["model"] == "configured-model"
    assert completions.received_payload["max_tokens"] == 40
    assert response.id == "chatcmpl-mocked"
    assert response.choices[0].message.content == "Mocked provider response"
    assert response.usage.total_tokens == 19

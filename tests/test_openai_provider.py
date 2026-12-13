"""OpenAI adapter configuration tests."""

import asyncio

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

"""Provider registry selection and model discovery unit tests."""

import asyncio

from app.schemas import ChatCompletionRequest, ChatMessage
from app.services.chat import ChatCompletionService
from tests.fakes import FakeProvider


class NamedFakeProvider(FakeProvider):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name


def test_service_can_select_a_registered_provider() -> None:
    openai_provider = NamedFakeProvider("openai")
    anthropic_provider = NamedFakeProvider("anthropic")
    service = ChatCompletionService(
        provider=None,
        default_model="openai-test-model",
        providers={
            "openai": openai_provider,
            "anthropic": anthropic_provider,
        },
        default_provider="openai",
        default_models={
            "openai": "openai-test-model",
            "anthropic": "anthropic-test-model",
        },
    )

    response = asyncio.run(
        service.complete(
            ChatCompletionRequest(
                provider="anthropic",
                messages=[ChatMessage(role="user", content="Hello")],
            )
        )
    )

    assert response.model == "anthropic-test-model"
    assert anthropic_provider.last_request is not None
    assert anthropic_provider.last_request.model == "anthropic-test-model"
    assert openai_provider.last_request is None


def test_service_lists_models_from_configured_providers() -> None:
    service = ChatCompletionService(
        provider=None,
        default_model="openai-test-model",
        providers={
            "openai": NamedFakeProvider("openai"),
            "anthropic": NamedFakeProvider("anthropic"),
        },
        default_provider="openai",
        default_models={
            "openai": "openai-test-model",
            "anthropic": "anthropic-test-model",
        },
    )

    model_pairs = {(item.id, item.owned_by) for item in service.list_models()}

    assert ("openai-test-model", "openai") in model_pairs
    assert ("anthropic-test-model", "anthropic") in model_pairs

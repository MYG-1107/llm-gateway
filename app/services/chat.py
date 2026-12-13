"""Provider-independent chat completion orchestration."""

from app.providers.base import ChatCompletionProvider
from app.providers.errors import ProviderConfigurationError
from app.schemas import ChatCompletionRequest, ChatCompletionResponse, ModelCard


class ChatCompletionService:
    """Select a registered provider and normalize its model selection."""

    def __init__(
        self,
        provider: ChatCompletionProvider | None,
        default_model: str,
        *,
        providers: dict[str, ChatCompletionProvider] | None = None,
        default_provider: str | None = None,
        default_models: dict[str, str] | None = None,
    ) -> None:
        registry = providers or ({provider.name: provider} if provider else {})
        if not registry:
            raise ValueError("At least one LLM provider must be registered.")

        selected_default = default_provider or (provider.name if provider else None)
        if selected_default not in registry:
            raise ValueError("The default provider must exist in the provider registry.")

        self.providers = registry
        self.default_provider = selected_default
        self.provider = registry[selected_default]
        self.default_model = default_model
        self.default_models = default_models or {
            name: default_model for name in registry
        }

    @property
    def is_ready(self) -> bool:
        """Readiness means the selected default provider is configured."""
        return self.provider.is_configured

    def list_models(self) -> list[ModelCard]:
        """Return one configured default model card for each configured provider."""
        return [
            ModelCard(id=self.default_models[name], owned_by=name)
            for name, provider in self.providers.items()
            if provider.is_configured and name in self.default_models
        ]

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        provider_name = request.provider or self.default_provider
        provider = self.providers.get(provider_name)
        if provider is None or not provider.is_configured:
            raise ProviderConfigurationError()

        model = request.model or self.default_models.get(provider_name)
        if not model:
            raise ProviderConfigurationError()

        normalized_request = request.model_copy(
            update={"provider": None, "model": model}
        )
        return await provider.complete(normalized_request)

    async def aclose(self) -> None:
        """Close every registered provider during application shutdown."""
        for provider in self.providers.values():
            await provider.aclose()

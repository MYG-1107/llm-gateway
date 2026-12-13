"""Provider selection, bounded retry, and multi-provider failover orchestration."""

import asyncio
import random
from dataclasses import dataclass

from app.providers.base import ChatCompletionProvider
from app.providers.errors import (
    ProviderCircuitOpenError,
    ProviderConfigurationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from app.resilience.circuit_breaker import CircuitBreakerRegistry
from app.schemas import ChatCompletionRequest, ChatCompletionResponse, ModelCard


@dataclass(frozen=True, slots=True)
class ProviderRoute:
    """One provider/model candidate in the configured route order."""

    provider: str
    model: str


@dataclass(frozen=True, slots=True)
class ChatCompletionOutcome:
    """Completion result plus the provider/model that actually served the request."""

    response: ChatCompletionResponse
    provider: str
    model: str
    attempts: int


class ChatCompletionService:
    """Select a route, retry transient failures, and fall back without hiding errors."""

    def __init__(
        self,
        provider: ChatCompletionProvider | None,
        default_model: str,
        *,
        providers: dict[str, ChatCompletionProvider] | None = None,
        default_provider: str | None = None,
        default_models: dict[str, str] | None = None,
        fallback_providers: list[str] | None = None,
        max_retries: int = 1,
        retry_base_seconds: float = 0.25,
        retry_max_seconds: float = 2.0,
        circuit_breaker: CircuitBreakerRegistry | None = None,
    ) -> None:
        registry = providers or ({provider.name: provider} if provider else {})
        if not registry:
            raise ValueError("At least one LLM provider must be registered.")

        selected_default = default_provider or (provider.name if provider else None)
        if selected_default not in registry:
            raise ValueError("The default provider must exist in the provider registry.")
        if max_retries < 0:
            raise ValueError("max_retries must be zero or greater.")
        if retry_base_seconds < 0 or retry_max_seconds < 0:
            raise ValueError("Retry delays must be zero or greater.")

        self.providers = registry
        self.default_provider = selected_default
        self.provider = registry[selected_default]
        self.default_model = default_model
        self.default_models = default_models or {
            name: default_model for name in registry
        }
        self.fallback_providers = list(fallback_providers or [])
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self.retry_max_seconds = retry_max_seconds
        self.circuit_breaker = circuit_breaker or CircuitBreakerRegistry()

    @property
    def is_ready(self) -> bool:
        """Readiness means the selected primary provider is configured."""
        return self.provider.is_configured

    def list_models(self) -> list[ModelCard]:
        """Return one configured default model card for each configured provider."""
        return [
            ModelCard(id=self.default_models[name], owned_by=name)
            for name, provider in self.providers.items()
            if provider.is_configured and name in self.default_models
        ]

    def resolve_routes(self, request: ChatCompletionRequest) -> list[ProviderRoute]:
        """Build the priced primary/fallback sequence for this request.

        An explicit provider pins the request to that provider. Otherwise the default
        provider is followed by FALLBACK_PROVIDERS. A caller-supplied model applies to
        the primary only; each fallback uses its own configured default model.
        """
        primary = request.provider or self.default_provider
        provider_names = [primary]
        if request.provider is None:
            provider_names.extend(self.fallback_providers)

        routes: list[ProviderRoute] = []
        seen: set[str] = set()
        for index, name in enumerate(provider_names):
            if name in seen:
                continue
            seen.add(name)
            candidate_provider = self.providers.get(name)
            if candidate_provider is None or not candidate_provider.is_configured:
                if index == 0:
                    raise ProviderConfigurationError()
                continue

            candidate_model = (
                request.model if index == 0 and request.model else self.default_models.get(name)
            )
            if not candidate_model:
                if index == 0:
                    raise ProviderConfigurationError()
                continue
            routes.append(ProviderRoute(provider=name, model=candidate_model))

        if not routes:
            raise ProviderConfigurationError()
        return routes

    def _retry_delay(self, retry_index: int) -> float:
        """Return capped exponential backoff with bounded jitter."""
        base = min(
            self.retry_max_seconds,
            self.retry_base_seconds * (2**retry_index),
        )
        return base * random.uniform(0.75, 1.25) if base else 0.0

    async def complete_with_route(
        self,
        request: ChatCompletionRequest,
    ) -> ChatCompletionOutcome:
        """Execute a route and report the actual provider/model used."""
        routes = self.resolve_routes(request)
        attempts = 0
        last_transient_error: ProviderError | None = None

        for route in routes:
            provider = self.providers[route.provider]
            if not await self.circuit_breaker.allow_request(route.provider):
                continue

            normalized_request = request.model_copy(
                update={"provider": None, "model": route.model}
            )
            for retry_index in range(self.max_retries + 1):
                attempts += 1
                try:
                    response = await provider.complete(normalized_request)
                    await self.circuit_breaker.record_success(route.provider)
                    return ChatCompletionOutcome(
                        response=response,
                        provider=route.provider,
                        model=route.model,
                        attempts=attempts,
                    )
                except (ProviderRateLimitError, ProviderUnavailableError) as exc:
                    last_transient_error = exc
                    await self.circuit_breaker.record_failure(route.provider)
                    if retry_index < self.max_retries:
                        delay = self._retry_delay(retry_index)
                        if delay:
                            await asyncio.sleep(delay)
                        continue
                    break
                except ProviderError:
                    await self.circuit_breaker.release_probe(route.provider)
                    raise
                except Exception:
                    await self.circuit_breaker.release_probe(route.provider)
                    raise

        if last_transient_error is not None:
            raise last_transient_error
        raise ProviderCircuitOpenError()

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        """Compatibility method returning only the normalized completion response."""
        outcome = await self.complete_with_route(request)
        return outcome.response

    async def provider_health(self) -> dict:
        """Return provider configuration and circuit state for admin diagnostics."""
        states = await self.circuit_breaker.snapshot(list(self.providers))
        return {
            "default_provider": self.default_provider,
            "fallback_order": list(self.fallback_providers),
            "providers": [
                {
                    "provider": name,
                    "configured": provider.is_configured,
                    "circuit": states.get(name, {"state": "closed", "failure_count": 0}),
                }
                for name, provider in self.providers.items()
            ],
        }

    async def aclose(self) -> None:
        """Close every registered provider during application shutdown."""
        for provider in self.providers.values():
            await provider.aclose()

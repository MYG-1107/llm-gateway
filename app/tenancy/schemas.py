"""Request and response contracts for admin tenancy operations."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


_ALLOWED_PROVIDERS = {"openai", "anthropic", "ollama"}


def _validate_provider_allowlist(value: list[str] | None) -> list[str] | None:
    if value is not None and (
        len(value) != len(set(value)) or not set(value) <= _ALLOWED_PROVIDERS
    ):
        raise ValueError(
            "allowed_providers must contain unique supported providers: "
            "openai, anthropic, ollama."
        )
    return value


def _validate_model_allowlist(value: list[str] | None) -> list[str] | None:
    invalid = value is not None and (
        len(value) != len(set(value))
        or any(not item or item != item.strip() or len(item) > 128 for item in value)
    )
    if invalid:
        raise ValueError(
            "allowed_models must contain unique, non-empty model IDs up to "
            "128 characters without surrounding whitespace."
        )
    return value


class TeamCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    requests_per_minute: int = Field(default=60, ge=1, le=100000)
    tokens_per_minute: int = Field(default=60000, ge=1, le=100000000)
    daily_budget_usd: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=6)
    monthly_budget_usd: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=6)
    allowed_providers: list[str] | None = None
    allowed_models: list[str] | None = None
    max_prompt_tokens: int | None = Field(default=None, ge=1, le=2000000)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=2000000)
    max_context_tokens: int | None = Field(default=None, ge=1, le=2000000)
    allow_streaming: bool = True
    allow_tool_calling: bool = True
    allow_structured_outputs: bool = True
    allow_response_cache: bool = True

    @field_validator("allowed_providers")
    @classmethod
    def validate_allowed_providers(cls, value: list[str] | None) -> list[str] | None:
        return _validate_provider_allowlist(value)

    @field_validator("allowed_models")
    @classmethod
    def validate_allowed_models(cls, value: list[str] | None) -> list[str] | None:
        return _validate_model_allowlist(value)


class TeamResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    is_active: bool
    requests_per_minute: int
    tokens_per_minute: int
    daily_budget_usd: Decimal | None
    monthly_budget_usd: Decimal | None
    allowed_providers: list[str] | None = None
    allowed_models: list[str] | None = None
    max_prompt_tokens: int | None = None
    max_completion_tokens: int | None = None
    max_context_tokens: int | None = None
    allow_streaming: bool = True
    allow_tool_calling: bool = True
    allow_structured_outputs: bool = True
    allow_response_cache: bool = True
    created_at: datetime


class TeamPolicyUpdateRequest(BaseModel):
    """Partial admin update; null removes restrictions and [] denies all."""

    model_config = ConfigDict(extra="forbid")

    allowed_providers: list[str] | None = None
    allowed_models: list[str] | None = None

    @field_validator("allowed_providers")
    @classmethod
    def validate_allowed_providers(cls, value: list[str] | None) -> list[str] | None:
        return _validate_provider_allowlist(value)

    @field_validator("allowed_models")
    @classmethod
    def validate_allowed_models(cls, value: list[str] | None) -> list[str] | None:
        return _validate_model_allowlist(value)


class TeamUsagePolicyUpdateRequest(BaseModel):
    """Partial team usage/feature policy update; null token limits clear that limit."""

    model_config = ConfigDict(extra="forbid")

    max_prompt_tokens: int | None = Field(default=None, ge=1, le=2000000)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=2000000)
    max_context_tokens: int | None = Field(default=None, ge=1, le=2000000)
    allow_streaming: bool | None = None
    allow_tool_calling: bool | None = None
    allow_structured_outputs: bool | None = None
    allow_response_cache: bool | None = None


class ApiKeyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    expires_at: datetime | None = None


class ApiKeyCreatedResponse(BaseModel):
    id: str
    team_id: str
    name: str
    key_prefix: str
    api_key: str
    created_at: datetime
    expires_at: datetime | None
    warning: str = "Store this key securely. It will not be shown again."


class ApiKeyRevokedResponse(BaseModel):
    id: str
    is_active: bool

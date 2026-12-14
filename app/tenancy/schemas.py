"""Request and response contracts for admin tenancy operations."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


_ALLOWED_PROVIDERS = {"openai", "anthropic", "ollama"}


def _validate_provider_allowlist(value: list[str] | None) -> list[str] | None:
    if value is not None and (len(value) != len(set(value)) or not set(value) <= _ALLOWED_PROVIDERS):
        raise ValueError("allowed_providers must contain unique supported providers: openai, anthropic, ollama.")
    return value


def _validate_model_allowlist(value: list[str] | None) -> list[str] | None:
    if value is not None and (len(value) != len(set(value)) or any(not item or item != item.strip() or len(item) > 128 for item in value)):
        raise ValueError("allowed_models must contain unique, non-empty model IDs up to 128 characters without surrounding whitespace.")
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

    _validate_providers = field_validator("allowed_providers")(_validate_provider_allowlist)
    _validate_models = field_validator("allowed_models")(_validate_model_allowlist)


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
    created_at: datetime


class TeamPolicyUpdateRequest(BaseModel):
    """Partial admin update; null removes restrictions and [] denies all."""

    model_config = ConfigDict(extra="forbid")

    allowed_providers: list[str] | None = None
    allowed_models: list[str] | None = None

    _validate_providers = field_validator("allowed_providers")(_validate_provider_allowlist)
    _validate_models = field_validator("allowed_models")(_validate_model_allowlist)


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

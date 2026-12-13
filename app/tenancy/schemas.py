"""Request and response contracts for admin tenancy operations."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class TeamCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)
    requests_per_minute: int = Field(default=60, ge=1, le=100000)
    tokens_per_minute: int = Field(default=60000, ge=1, le=100000000)
    daily_budget_usd: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=6)
    monthly_budget_usd: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=6)


class TeamResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    is_active: bool
    requests_per_minute: int
    tokens_per_minute: int
    daily_budget_usd: Decimal | None
    monthly_budget_usd: Decimal | None
    created_at: datetime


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

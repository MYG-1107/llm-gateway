"""Admin and reporting schemas for usage and cost management."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


ProviderName = Literal["openai", "anthropic", "ollama"]


class ModelPricingUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderName
    model: str = Field(min_length=1, max_length=160)
    input_price_per_million_usd: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    output_price_per_million_usd: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    is_active: bool = True


class ModelPricingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider: str
    model: str
    input_price_per_million_usd: Decimal
    output_price_per_million_usd: Decimal
    is_active: bool
    updated_at: datetime


class ModelPolicyUpsertRequest(BaseModel):
    """Complete operator policy for one provider/model combination."""

    model_config = ConfigDict(extra="forbid")

    provider: ProviderName
    model: str = Field(min_length=1, max_length=160)
    is_enabled: bool = True
    max_context_tokens: int | None = Field(default=None, ge=1, le=2000000)
    max_prompt_tokens: int | None = Field(default=None, ge=1, le=2000000)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=2000000)
    supports_streaming: bool = True
    supports_tool_calling: bool = True
    supports_structured_outputs: bool = True


class ModelPolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider: str
    model: str
    is_enabled: bool
    max_context_tokens: int | None
    max_prompt_tokens: int | None
    max_completion_tokens: int | None
    supports_streaming: bool
    supports_tool_calling: bool
    supports_structured_outputs: bool
    updated_at: datetime


class UsageRecordResponse(BaseModel):
    id: str
    request_id: str
    provider: str
    model: str
    status: str
    cache_hit: bool
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    reserved_cost_usd: Decimal
    actual_cost_usd: Decimal
    latency_ms: int | None
    error_code: str | None
    created_at: datetime
    completed_at: datetime | None


class TeamUsageSummary(BaseModel):
    team_id: str
    period_start: date
    period_end: date
    request_count: int
    successful_requests: int
    failed_requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    actual_cost_usd: Decimal
    pending_reserved_cost_usd: Decimal


class TeamBudgetUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_budget_usd: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=6)
    monthly_budget_usd: Decimal | None = Field(
        default=None, ge=0, max_digits=14, decimal_places=6
    )


class TeamBudgetResponse(BaseModel):
    team_id: str
    daily_budget_usd: Decimal | None
    monthly_budget_usd: Decimal | None


class TeamUsageReport(BaseModel):
    summary: TeamUsageSummary
    records: list[UsageRecordResponse]

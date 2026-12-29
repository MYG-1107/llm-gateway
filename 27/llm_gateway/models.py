"""Typed response models for the public gateway API."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GatewayResponseModel(BaseModel):
    """Allow additive fields so newer gateway versions remain forward-compatible."""

    model_config = ConfigDict(extra="allow")


class TokenUsage(GatewayResponseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class CompletionChoice(GatewayResponseModel):
    index: int
    message: dict[str, Any]
    finish_reason: str | None = None


class ChatCompletion(GatewayResponseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[CompletionChoice] = Field(default_factory=list)
    usage: TokenUsage = Field(default_factory=TokenUsage)


class ModelCard(GatewayResponseModel):
    id: str
    object: str = "model"
    owned_by: str


class ModelList(GatewayResponseModel):
    object: str = "list"
    data: list[ModelCard] = Field(default_factory=list)

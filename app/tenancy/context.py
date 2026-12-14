"""Authenticated team context passed to gateway handlers."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TeamContext:
    id: str
    name: str
    requests_per_minute: int
    tokens_per_minute: int
    allowed_providers: tuple[str, ...] | None = None
    allowed_models: tuple[str, ...] | None = None

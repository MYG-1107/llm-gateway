"""Authenticated team context passed to gateway handlers."""

from dataclasses import dataclass

_DEFAULT_SCOPES=("chat:completions","chat:stream","chat:tools","chat:structured_outputs")


@dataclass(frozen=True,slots=True)
class TeamContext:
    id: str
    name: str
    requests_per_minute: int
    tokens_per_minute: int
    allowed_providers: tuple[str,...]|None=None
    allowed_models: tuple[str,...]|None=None
    max_prompt_tokens: int|None=None
    max_completion_tokens: int|None=None
    max_context_tokens: int|None=None
    allow_streaming: bool=True
    allow_tool_calling: bool=True
    allow_structured_outputs: bool=True
    allow_response_cache: bool=True
    api_key_id: str|None=None
    api_key_scopes: tuple[str,...]=_DEFAULT_SCOPES
    api_key_requests_per_minute: int|None=None
    api_key_tokens_per_minute: int|None=None

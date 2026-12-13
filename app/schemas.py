"""Provider-neutral API schemas."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ProviderName = Literal["openai", "anthropic", "ollama"]


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


def _validate_schema_tree(node: Any, *, strict: bool, depth: int = 0, budget: list[int]) -> None:
    """Bound schema complexity and enforce the portable strict-object subset."""
    if depth > 32:
        raise ValueError("JSON schema nesting cannot exceed 32 levels.")
    budget[0] += 1
    if budget[0] > 2048:
        raise ValueError("JSON schema cannot contain more than 2048 nodes.")

    if isinstance(node, dict):
        reference = node.get("$ref")
        if reference is not None and (
            not isinstance(reference, str)
            or (reference != "#" and not reference.startswith("#/"))
        ):
            raise ValueError("Only local JSON schema references are supported.")

        if node.get("type") == "object":
            properties = node.get("properties", {})
            required = node.get("required", [])
            if not isinstance(properties, dict):
                raise ValueError("Object schema properties must be an object.")
            if not isinstance(required, list) or not all(
                isinstance(item, str) for item in required
            ):
                raise ValueError("Object schema required must be a list of field names.")
            if not set(required).issubset(properties):
                raise ValueError("Object schema required contains an unknown property.")
            if strict:
                if node.get("additionalProperties") is not False:
                    raise ValueError(
                        "Strict portable object schemas must set additionalProperties to false."
                    )
                if set(required) != set(properties):
                    raise ValueError(
                        "Strict portable object schemas must require every declared property."
                    )

        for child in node.values():
            if isinstance(child, (dict, list)):
                _validate_schema_tree(
                    child,
                    strict=strict,
                    depth=depth + 1,
                    budget=budget,
                )
    elif isinstance(node, list):
        for child in node:
            if isinstance(child, (dict, list)):
                _validate_schema_tree(
                    child,
                    strict=strict,
                    depth=depth + 1,
                    budget=budget,
                )


class JSONSchemaDefinition(BaseModel):
    """Named JSON Schema definition passed to native provider constrained-output APIs."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str = Field(
        default="response",
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
    )
    description: str | None = Field(default=None, max_length=512)
    schema_definition: dict[str, Any] = Field(alias="schema")
    strict: Literal[True] = True

    @model_validator(mode="after")
    def validate_schema(self) -> "JSONSchemaDefinition":
        if self.schema_definition.get("type") != "object":
            raise ValueError("The root JSON schema must be an object.")
        _validate_schema_tree(
            self.schema_definition,
            strict=self.strict,
            budget=[0],
        )
        return self


class JSONSchemaResponseFormat(BaseModel):
    """OpenAI-compatible structured-output request envelope."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["json_schema"] = "json_schema"
    json_schema: JSONSchemaDefinition


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderName | None = None
    model: str | None = Field(default=None, min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1)
    stream: bool = False
    response_format: JSONSchemaResponseFormat | None = None


class CompletionChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None


class CompletionChoice(BaseModel):
    index: int
    message: CompletionChoiceMessage
    finish_reason: str | None = None


class TokenUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatCompletionResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[CompletionChoice]
    usage: TokenUsage


class ModelCard(BaseModel):
    id: str
    object: Literal["model"] = "model"
    owned_by: str


class ModelList(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelCard]

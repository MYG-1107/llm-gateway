"""Provider-neutral API schemas."""

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ProviderName = Literal["openai", "anthropic", "ollama"]
TOOL_NAME_PATTERN = r"^[a-zA-Z0-9_-]{1,64}$"
MAX_TOOLS = 32
MAX_TOOL_SCHEMA_BYTES = 65_536


def _validate_schema_tree(node: Any, *, strict: bool, depth: int = 0, budget: list[int]) -> None:
    """Bound JSON Schema complexity and optionally enforce strict object schemas."""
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
        pattern=TOOL_NAME_PATTERN,
    )
    description: str | None = Field(default=None, max_length=512)
    schema_definition: dict[str, Any] = Field(alias="schema")
    strict: Literal[True] = True

    @model_validator(mode="after")
    def validate_schema(self) -> "JSONSchemaDefinition":
        if self.schema_definition.get("type") != "object":
            raise ValueError("The root JSON schema must be an object.")
        _validate_schema_tree(self.schema_definition, strict=True, budget=[0])
        return self


class JSONSchemaResponseFormat(BaseModel):
    """OpenAI-compatible structured-output request envelope."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["json_schema"] = "json_schema"
    json_schema: JSONSchemaDefinition


class FunctionToolDefinition(BaseModel):
    """A portable function definition. The gateway describes tools but never executes them."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64, pattern=TOOL_NAME_PATTERN)
    description: str | None = Field(default=None, max_length=1024)
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    strict: bool = False

    @model_validator(mode="after")
    def validate_parameters(self) -> "FunctionToolDefinition":
        if self.parameters.get("type") != "object":
            raise ValueError("Function tool parameters must have an object root schema.")
        _validate_schema_tree(self.parameters, strict=self.strict, budget=[0])
        return self


class ChatCompletionTool(BaseModel):
    """OpenAI-compatible function tool envelope shared by provider adapters."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["function"] = "function"
    function: FunctionToolDefinition


class NamedToolChoiceFunction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64, pattern=TOOL_NAME_PATTERN)


class NamedToolChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["function"] = "function"
    function: NamedToolChoiceFunction


ToolChoice = Literal["none", "auto", "required"] | NamedToolChoice


class MessageToolCallFunction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64, pattern=TOOL_NAME_PATTERN)
    arguments: str = Field(max_length=MAX_TOOL_SCHEMA_BYTES)


class MessageToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    type: Literal["function"] = "function"
    function: MessageToolCallFunction


class ToolCallDeltaFunction(BaseModel):
    """A possibly partial function-call delta in a streamed completion."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=64)
    arguments: str | None = Field(default=None, max_length=MAX_TOOL_SCHEMA_BYTES)


class ToolCallDelta(BaseModel):
    """OpenAI-compatible streamed tool-call delta."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0)
    id: str | None = Field(default=None, max_length=128)
    type: Literal["function"] | None = None
    function: ToolCallDeltaFunction | None = None


class ChatMessage(BaseModel):
    """Chat history message, including the assistant/tool hand-off records."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=64)
    tool_call_id: str | None = Field(default=None, min_length=1, max_length=128)
    tool_calls: list[MessageToolCall] | None = None

    @model_validator(mode="after")
    def validate_message_shape(self) -> "ChatMessage":
        if self.role in {"system", "user"} and self.content is None:
            raise ValueError("System and user messages require content.")
        if self.role == "tool":
            if self.content is None or self.tool_call_id is None:
                raise ValueError("Tool messages require content and tool_call_id.")
            if self.tool_calls:
                raise ValueError("Tool messages cannot contain tool_calls.")
        elif self.tool_call_id is not None:
            raise ValueError("tool_call_id is only valid on tool messages.")
        if self.tool_calls and self.role != "assistant":
            raise ValueError("Only assistant messages may contain tool_calls.")
        if self.role == "assistant" and self.content is None and not self.tool_calls:
            raise ValueError("Assistant messages require content or tool_calls.")
        return self


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderName | None = None
    model: str | None = Field(default=None, min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1)
    stream: bool = False
    response_format: JSONSchemaResponseFormat | None = None
    tools: list[ChatCompletionTool] | None = None
    tool_choice: ToolChoice | None = None

    @model_validator(mode="after")
    def validate_tools(self) -> "ChatCompletionRequest":
        if self.tools is not None:
            if len(self.tools) > MAX_TOOLS:
                raise ValueError("A request may define at most 32 tools.")
            names = [tool.function.name for tool in self.tools]
            if len(names) != len(set(names)):
                raise ValueError("Function tool names must be unique.")
            serialized = json.dumps(
                [tool.model_dump(exclude_none=True) for tool in self.tools],
                separators=(",", ":"),
                ensure_ascii=False,
            )
            if len(serialized.encode("utf-8")) > MAX_TOOL_SCHEMA_BYTES:
                raise ValueError("Combined function tool definitions exceed 64 KiB.")
        if self.tool_choice is not None and self.tool_choice != "none":
            if not self.tools:
                raise ValueError("tool_choice requires at least one tool definition.")
        if isinstance(self.tool_choice, NamedToolChoice):
            selected = self.tool_choice.function.name
            if not any(tool.function.name == selected for tool in self.tools or []):
                raise ValueError("tool_choice references a function not present in tools.")

        seen_call_ids: set[str] = set()
        pending_call_ids: set[str] = set()
        for message in self.messages:
            for call in message.tool_calls or []:
                if call.id in seen_call_ids:
                    raise ValueError("Tool call IDs must be unique across the conversation.")
                seen_call_ids.add(call.id)
                pending_call_ids.add(call.id)
            if message.role == "tool":
                if message.tool_call_id not in pending_call_ids:
                    raise ValueError("Tool result must reference an earlier assistant tool call.")
                pending_call_ids.remove(message.tool_call_id)
        return self


class CompletionChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[MessageToolCall] | None = None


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

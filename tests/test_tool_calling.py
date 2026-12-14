"""Provider-neutral function tool schemas and API round-trip tests."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.providers.base import ProviderStreamChunk
from app.schemas import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    CompletionChoice,
    CompletionChoiceMessage,
    MessageToolCall,
    MessageToolCallFunction,
    TokenUsage,
    ToolCallDelta,
    ToolCallDeltaFunction,
)
from tests.fakes import FakeProvider, FakeRateLimiter


VALID_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}


def test_function_tool_schema_is_validated_and_kept_provider_neutral() -> None:
    request = ChatCompletionRequest.model_validate(
        {
            "messages": [{"role": "user", "content": "Weather in Oslo?"}],
            "tools": [VALID_TOOL],
            "tool_choice": "auto",
        }
    )
    assert request.tools is not None
    assert request.tools[0].function.name == "get_weather"
    assert request.tools[0].function.parameters["properties"]["city"]["type"] == "string"


@pytest.mark.parametrize(
    "tool",
    [
        {
            **VALID_TOOL,
            "function": {**VALID_TOOL["function"], "name": "bad tool name"},
        },
        {
            **VALID_TOOL,
            "function": {
                **VALID_TOOL["function"],
                "parameters": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
        },
        {
            **VALID_TOOL,
            "function": {
                **VALID_TOOL["function"],
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            },
        },
    ],
)
def test_invalid_or_nonportable_strict_tool_schemas_are_rejected(tool: dict) -> None:
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate(
            {
                "messages": [{"role": "user", "content": "Weather?"}],
                "tools": [tool],
            }
        )


def test_duplicate_tool_names_and_tool_choice_mismatch_are_rejected() -> None:
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate(
            {
                "messages": [{"role": "user", "content": "Weather?"}],
                "tools": [VALID_TOOL, VALID_TOOL],
            }
        )
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate(
            {
                "messages": [{"role": "user", "content": "Weather?"}],
                "tools": [VALID_TOOL],
                "tool_choice": {
                    "type": "function",
                    "function": {"name": "lookup_currency"},
                },
            }
        )


def test_tool_result_requires_call_id_and_assistant_tool_calls_are_supported() -> None:
    assistant = ChatMessage.model_validate(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_weather_1",
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "arguments": "{\"city\":\"Oslo\"}",
                    },
                }
            ],
        }
    )
    assert assistant.tool_calls is not None
    tool_result = ChatMessage.model_validate(
        {
            "role": "tool",
            "tool_call_id": "call_weather_1",
            "content": "{\"temperature_c\": 6}",
        }
    )
    assert tool_result.role == "tool"
    with pytest.raises(ValidationError):
        ChatMessage.model_validate({"role": "tool", "content": "missing call id"})
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate(
            {
                "messages": [
                    {
                        "role": "tool",
                        "tool_call_id": "call_not_in_history",
                        "content": "orphan tool result",
                    }
                ]
            }
        )


def test_non_streaming_api_returns_normalized_tool_call_and_accepts_tool_history(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    call = MessageToolCall(
        id="call_weather_1",
        function=MessageToolCallFunction(
            name="get_weather",
            arguments="{\"city\":\"Oslo\"}",
        ),
    )
    fake_provider.response_override = ChatCompletionResponse(
        id="chatcmpl-tool-test",
        created=1_765_000_000,
        model="test-model",
        choices=[
            CompletionChoice(
                index=0,
                message=CompletionChoiceMessage(content=None, tool_calls=[call]),
                finish_reason="tool_calls",
            )
        ],
        usage=TokenUsage(prompt_tokens=20, completion_tokens=7, total_tokens=27),
    )
    history = [
        {"role": "user", "content": "What is the weather in Oslo?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_weather_1",
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "arguments": "{\"city\":\"Oslo\"}",
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_weather_1",
            "content": "{\"temperature_c\":6}",
        },
        {"role": "user", "content": "Summarize the result."},
    ]
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": history,
            "tools": [VALID_TOOL],
            "tool_choice": "auto",
            "max_tokens": 64,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["finish_reason"] == "tool_calls"
    assert body["choices"][0]["message"]["tool_calls"][0]["function"] == {
        "name": "get_weather",
        "arguments": "{\"city\":\"Oslo\"}",
    }
    assert fake_provider.last_request is not None
    assert fake_provider.last_request.messages[-2].role == "tool"
    assert fake_provider.last_request.tools is not None
    assert fake_provider.last_request.tool_choice == "auto"
    # Definition and tool-history bytes are included in team TPM admission control.
    assert fake_limiter.consumed[-1]["estimated_tokens"] > 64


def test_streaming_api_emits_openai_compatible_tool_call_deltas(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    fake_provider.stream_override = [
        ProviderStreamChunk(
            tool_calls=[
                ToolCallDelta(
                    index=0,
                    id="call_weather_stream",
                    type="function",
                    function=ToolCallDeltaFunction(
                        name="get_weather",
                        arguments="{\"city\":\"Oslo\"}",
                    ),
                )
            ]
        ),
        ProviderStreamChunk(
            finish_reason="tool_calls",
            usage=TokenUsage(prompt_tokens=18, completion_tokens=8, total_tokens=26),
            response_id="chatcmpl-tool-stream",
            created=1_765_000_000,
            model="test-model",
        ),
    ]
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Weather in Oslo?"}],
            "tools": [VALID_TOOL],
            "stream": True,
            "max_tokens": 32,
        },
    )

    assert response.status_code == 200
    events = [
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    chunks = [json.loads(item) for item in events if item != "[DONE]"]
    call_chunks = [
        chunk["choices"][0]["delta"]["tool_calls"]
        for chunk in chunks
        if chunk.get("choices")
        and chunk["choices"][0]["delta"].get("tool_calls")
    ]
    assert call_chunks
    assert call_chunks[0][0]["index"] == 0
    assert call_chunks[0][0]["function"]["name"] == "get_weather"
    assert call_chunks[0][0]["function"]["arguments"] == "{\"city\":\"Oslo\"}"
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"]["total_tokens"] == 26
    assert events[-1] == "[DONE]"

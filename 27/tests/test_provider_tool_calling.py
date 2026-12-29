"""Provider-neutral tool calling tests shared by the three adapters."""

import asyncio
from types import SimpleNamespace

from app.config import Settings
from app.providers.anthropic import AnthropicProvider
from app.providers.ollama import OllamaProvider
from app.providers.openai import OpenAIProvider
from app.schemas import ChatCompletionRequest


TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get weather in a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


def _request() -> ChatCompletionRequest:
    return ChatCompletionRequest.model_validate(
        {
            "messages": [{"role": "user", "content": "Weather in Oslo?"}],
            "tools": [TOOL],
            "tool_choice": "auto",
        }
    )


def test_openai_adapter_maps_tools_and_normalizes_tool_response() -> None:
    provider = OpenAIProvider(
        Settings(_env_file=None, openai_api_key="test-key", openai_model="test-model")
    )

    class FakeCompletions:
        payload = None

        async def create(self, **kwargs):
            self.payload = kwargs
            return SimpleNamespace(
                id="chatcmpl-tool",
                created=1_765_000_000,
                model="test-model",
                choices=[
                    SimpleNamespace(
                        index=0,
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="call_openai_1",
                                    function=SimpleNamespace(
                                        name="get_weather",
                                        arguments="{\"city\":\"Oslo\"}",
                                    ),
                                )
                            ],
                        ),
                        finish_reason="tool_calls",
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    completions = FakeCompletions()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    response = asyncio.run(provider.complete(_request()))

    assert completions.payload["tools"][0]["function"]["name"] == "get_weather"
    assert completions.payload["tool_choice"] == "auto"
    tool_call = response.choices[0].message.tool_calls[0]
    assert tool_call.function.name == "get_weather"
    assert tool_call.function.arguments == "{\"city\":\"Oslo\"}"
    assert response.choices[0].finish_reason == "tool_calls"


def test_anthropic_adapter_maps_tool_definitions_history_and_tool_use_result() -> None:
    provider = AnthropicProvider(
        Settings(
            _env_file=None,
            anthropic_api_key="test-key",
            anthropic_model="claude-test-model",
        )
    )

    class FakeMessages:
        payload = None

        async def create(self, **kwargs):
            self.payload = kwargs
            return SimpleNamespace(
                id="msg-tool",
                model="claude-test-model",
                content=[
                    SimpleNamespace(
                        type="tool_use",
                        id="toolu_123",
                        name="get_weather",
                        input={"city": "Oslo"},
                    )
                ],
                stop_reason="tool_use",
                usage=SimpleNamespace(input_tokens=11, output_tokens=6),
            )

    messages = FakeMessages()
    provider._client = SimpleNamespace(messages=messages)
    request = ChatCompletionRequest.model_validate(
        {
            "messages": [
                {"role": "user", "content": "Weather?"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_previous",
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
                    "tool_call_id": "call_previous",
                    "content": "6 C",
                },
                {"role": "user", "content": "And tomorrow?"},
            ],
            "tools": [TOOL],
            "tool_choice": "auto",
        }
    )
    response = asyncio.run(provider.complete(request))

    assert messages.payload["tools"][0]["name"] == "get_weather"
    assert messages.payload["tool_choice"] == {"type": "auto"}
    assert messages.payload["messages"][1]["content"][0]["type"] == "tool_use"
    assert messages.payload["messages"][2]["content"][0]["type"] == "tool_result"
    assert response.choices[0].finish_reason == "tool_calls"
    assert response.choices[0].message.tool_calls[0].id == "toolu_123"
    assert response.choices[0].message.tool_calls[0].function.arguments == "{\"city\":\"Oslo\"}"


def test_ollama_adapter_maps_tools_and_tool_call_history() -> None:
    provider = OllamaProvider(Settings(_env_file=None, ollama_model="llama-test"))

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "model": "llama-test",
                "created_at": "2026-12-14T10:00:00Z",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "get_weather",
                                "arguments": {"city": "Oslo"},
                            }
                        }
                    ],
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 20,
                "eval_count": 5,
            }

    class FakeClient:
        payload = None

        async def post(self, path, json):
            self.payload = json
            return FakeResponse()

    fake_client = FakeClient()
    provider._client = fake_client
    request = ChatCompletionRequest.model_validate(
        {
            "messages": [
                {"role": "user", "content": "Weather?"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_previous",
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
                    "tool_call_id": "call_previous",
                    "content": "6 C",
                },
            ],
            "tools": [TOOL],
        }
    )
    response = asyncio.run(provider.complete(request))

    assert fake_client.payload["tools"][0]["function"]["name"] == "get_weather"
    assert fake_client.payload["messages"][1]["tool_calls"][0]["function"]["arguments"] == {
        "city": "Oslo"
    }
    assert fake_client.payload["messages"][2]["tool_name"] == "get_weather"
    assert response.choices[0].finish_reason == "tool_calls"
    assert response.choices[0].message.tool_calls[0].function.name == "get_weather"


def test_ollama_rejects_forced_tool_choice_it_cannot_represent_natively() -> None:
    provider = OllamaProvider(Settings(_env_file=None))
    request = ChatCompletionRequest.model_validate(
        {
            "messages": [{"role": "user", "content": "Weather?"}],
            "tools": [TOOL],
            "tool_choice": "required",
        }
    )
    from app.providers.errors import ProviderRequestError

    try:
        provider._payload(request, stream=False)
    except ProviderRequestError:
        return
    raise AssertionError("Ollama must not silently ignore a forced tool-choice request.")

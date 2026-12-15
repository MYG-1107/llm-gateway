"""Tests for the synchronous and asynchronous Python clients."""

import asyncio
import json

import httpx
import pytest

from llm_gateway import (
    AsyncGatewayClient,
    GatewayAPIError,
    GatewayClient,
    GatewayConnectionError,
    GatewayProtocolError,
)


COMPLETION = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "created": 1,
    "model": "test-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Hello"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
}


def test_sync_chat_completion_sets_auth_and_idempotency_headers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer lgw_test"
        assert request.headers["Idempotency-Key"] == "request-123"
        assert json.loads(request.content)["messages"][0]["content"] == "Hi"
        return httpx.Response(200, json=COMPLETION)

    with GatewayClient(
        "lgw_test",
        base_url="https://gateway.example",
        transport=httpx.MockTransport(handler),
    ) as client:
        result = client.create_chat_completion(
            {"messages": [{"role": "user", "content": "Hi"}]},
            idempotency_key="request-123",
        )

    assert result.choices[0].message["content"] == "Hello"
    assert result.usage.total_tokens == 3


def test_sync_list_models_returns_typed_result() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={"object": "list", "data": [{"id": "gpt-test", "owned_by": "openai"}]},
        )

    with GatewayClient("lgw_test", transport=httpx.MockTransport(handler)) as client:
        result = client.list_models()

    assert result.data[0].id == "gpt-test"


def test_sync_api_error_preserves_gateway_error_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "detail": {
                    "error": "rate_limit_exceeded",
                    "limit": "team quota",
                    "message": "The quota has been exceeded.",
                }
            },
        )

    with GatewayClient("lgw_test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GatewayAPIError) as captured:
            client.create_chat_completion({"messages": [{"role": "user", "content": "Hi"}]})

    assert captured.value.status_code == 429
    assert captured.value.error == "rate_limit_exceeded"
    assert "quota" in captured.value.message


def test_non_stream_method_rejects_streaming_payload() -> None:
    with GatewayClient(
        "lgw_test",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=COMPLETION)),
    ) as client:
        with pytest.raises(ValueError, match="stream_chat_completion"):
            client.create_chat_completion(
                {"messages": [{"role": "user", "content": "Hi"}], "stream": True}
            )


def test_sync_stream_parses_events_and_stops_at_done_marker() -> None:
    body = (
        'data: {"id":"stream-1","choices":[{"delta":{"role":"assistant"}}]}\n\n'
        'data: {"id":"stream-1","choices":[{"delta":{"content":"Hello"}}]}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream"] is True
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    with GatewayClient("lgw_test", transport=httpx.MockTransport(handler)) as client:
        events = list(
            client.stream_chat_completion(
                {"messages": [{"role": "user", "content": "Hi"}]}
            )
        )

    assert len(events) == 2
    assert events[1]["choices"][0]["delta"]["content"] == "Hello"


def test_sync_stream_surfaces_streamed_error_frames() -> None:
    body = (
        'data: {"error":{"type":"stream_error","code":"stream_interrupted",'
        '"message":"Provider stream failed."}}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    with GatewayClient("lgw_test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GatewayAPIError) as captured:
            list(client.stream_chat_completion({"messages": [{"role": "user", "content": "Hi"}]}))

    assert captured.value.error == "stream_interrupted"
    assert captured.value.message == "Provider stream failed."


def test_client_rejects_authorization_header_override() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=COMPLETION))
    with GatewayClient("lgw_test", transport=transport) as client:
        with pytest.raises(ValueError, match="Authorization"):
            client.create_chat_completion(
                {"messages": [{"role": "user", "content": "Hi"}]},
                extra_headers={"authorization": "Bearer different"},
            )


def test_client_rejects_use_after_close() -> None:
    client = GatewayClient(
        "lgw_test",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=COMPLETION)),
    )
    client.close()
    with pytest.raises(RuntimeError, match="closed"):
        client.list_models()


def test_async_chat_completion_and_list_models() -> None:
    async def exercise() -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/models"):
                return httpx.Response(
                    200,
                    json={
                        "object": "list",
                        "data": [{"id": "claude-test", "owned_by": "anthropic"}],
                    },
                )
            return httpx.Response(200, json=COMPLETION)

        async with AsyncGatewayClient(
            "lgw_test",
            transport=httpx.MockTransport(handler),
        ) as client:
            completion = await client.create_chat_completion(
                {"messages": [{"role": "user", "content": "Hi"}]}
            )
            models = await client.list_models()

        assert completion.id == "chatcmpl-test"
        assert models.data[0].id == "claude-test"

    asyncio.run(exercise())


def test_async_stream_parses_sse_events() -> None:
    async def exercise() -> None:
        body = (
            'data: {"choices":[{"delta":{"content":"async"}}]}\n\n'
            "data: [DONE]\n\n"
        )

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

        async with AsyncGatewayClient(
            "lgw_test",
            transport=httpx.MockTransport(handler),
        ) as client:
            events = [
                event
                async for event in client.stream_chat_completion(
                    {"messages": [{"role": "user", "content": "Hi"}]}
                )
            ]

        assert events[0]["choices"][0]["delta"]["content"] == "async"

    asyncio.run(exercise())


def test_connection_errors_are_wrapped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    with GatewayClient("lgw_test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GatewayConnectionError):
            client.list_models()


def test_invalid_stream_json_raises_protocol_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="data: not-json\n\n",
            headers={"Content-Type": "text/event-stream"},
        )

    with GatewayClient("lgw_test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GatewayProtocolError):
            list(client.stream_chat_completion({"messages": [{"role": "user", "content": "Hi"}]}))

"""Synchronous and asynchronous clients for the LLM Gateway API."""

import json
from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any

import httpx

from llm_gateway.errors import (
    GatewayAPIError,
    GatewayConnectionError,
    GatewayProtocolError,
)
from llm_gateway.models import ChatCompletion, ModelList
from llm_gateway.sse import aiter_sse_data, iter_sse_data

DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_TIMEOUT_SECONDS = 30.0
USER_AGENT = "llm-gateway-python/0.1"


def _error_from_response(response: httpx.Response) -> GatewayAPIError:
    try:
        body: Any = response.json()
    except ValueError:
        body = {"message": response.text or "The gateway returned an HTTP error."}

    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        message = detail.get("message") or detail.get("error") or str(detail)
        error = detail.get("error") or detail.get("code")
    elif detail is not None:
        message = str(detail)
        error = body.get("error") if isinstance(body, dict) else None
    elif isinstance(body, dict):
        message = body.get("message") or body.get("error") or "The gateway rejected the request."
        error = body.get("error") or body.get("code")
    else:
        message = str(body)
        error = None

    return GatewayAPIError(
        status_code=response.status_code,
        error=str(error) if error is not None else None,
        message=str(message),
        body=body,
    )


def _stream_event(data: str) -> dict[str, Any] | None:
    if data.strip() == "[DONE]":
        return None
    try:
        payload = json.loads(data)
    except json.JSONDecodeError as exc:
        raise GatewayProtocolError("The gateway sent an invalid JSON SSE event.") from exc
    if not isinstance(payload, dict):
        raise GatewayProtocolError("The gateway SSE event must be a JSON object.")
    if "error" in payload:
        error_payload = payload["error"]
        if isinstance(error_payload, dict):
            raise GatewayAPIError(
                error=str(error_payload.get("code") or error_payload.get("type") or "stream_error"),
                message=str(error_payload.get("message") or "The completion stream failed."),
                body=payload,
            )
        raise GatewayAPIError(error="stream_error", message=str(error_payload), body=payload)
    return payload


def _request_headers(
    api_key: str,
    *,
    idempotency_key: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    for name, value in (extra_headers or {}).items():
        if name.lower() == "authorization":
            raise ValueError("Authorization is managed by the SDK and cannot be overridden.")
        headers[name] = value
    return headers


def _validate_api_key(api_key: str) -> None:
    if not api_key or not api_key.strip():
        raise ValueError("api_key must be a non-empty gateway API key.")


def _validate_timeout(timeout: float) -> None:
    if timeout <= 0:
        raise ValueError("timeout must be greater than zero.")


class GatewayClient:
    """Synchronous client for chat completions and model discovery."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        _validate_api_key(api_key)
        _validate_timeout(timeout)
        if transport is not None and http_client is not None:
            raise ValueError("Pass either transport or http_client, not both.")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._closed = False
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout, transport=transport)

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("GatewayClient is closed.")

    def _check_response(self, response: httpx.Response) -> None:
        if response.status_code >= 400:
            response.read()
            raise _error_from_response(response)

    def create_chat_completion(
        self,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> ChatCompletion:
        """Create a non-streaming completion. Idempotency keys apply to retryable operations."""
        self._ensure_open()
        if payload.get("stream"):
            raise ValueError("Use stream_chat_completion for streaming requests.")
        try:
            response = self._http.post(
                f"{self._base_url}/v1/chat/completions",
                json=dict(payload),
                headers=_request_headers(
                    self._api_key,
                    idempotency_key=idempotency_key,
                    extra_headers=extra_headers,
                ),
            )
            self._check_response(response)
        except httpx.HTTPError as exc:
            raise GatewayConnectionError("The gateway request could not be completed.") from exc
        try:
            return ChatCompletion.model_validate(response.json())
        except (ValueError, TypeError) as exc:
            raise GatewayProtocolError(
                "The gateway returned an invalid chat completion response."
            ) from exc

    def list_models(
        self,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> ModelList:
        """List models configured and permitted for the API key's team."""
        self._ensure_open()
        try:
            response = self._http.get(
                f"{self._base_url}/v1/models",
                headers=_request_headers(self._api_key, extra_headers=extra_headers),
            )
            self._check_response(response)
        except httpx.HTTPError as exc:
            raise GatewayConnectionError("The gateway request could not be completed.") from exc
        try:
            return ModelList.model_validate(response.json())
        except (ValueError, TypeError) as exc:
            raise GatewayProtocolError(
                "The gateway returned an invalid model list response."
            ) from exc

    def stream_chat_completion(
        self,
        payload: Mapping[str, Any],
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream decoded SSE events. The iterator owns the response until exhausted or closed."""
        self._ensure_open()
        stream_payload = dict(payload)
        stream_payload["stream"] = True
        try:
            with self._http.stream(
                "POST",
                f"{self._base_url}/v1/chat/completions",
                json=stream_payload,
                headers=_request_headers(
                    self._api_key,
                    extra_headers=extra_headers,
                ),
            ) as response:
                self._check_response(response)
                for data in iter_sse_data(response):
                    event = _stream_event(data)
                    if event is None:
                        break
                    yield event
        except httpx.HTTPError as exc:
            raise GatewayConnectionError("The gateway stream was interrupted.") from exc

    def close(self) -> None:
        """Close the connection pool if the client created it."""
        if not self._closed and self._owns_client:
            self._http.close()
        self._closed = True

    def __enter__(self) -> "GatewayClient":
        self._ensure_open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


class AsyncGatewayClient:
    """Asynchronous client with the same public methods as GatewayClient."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        _validate_api_key(api_key)
        _validate_timeout(timeout)
        if transport is not None and http_client is not None:
            raise ValueError("Pass either transport or http_client, not both.")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._closed = False
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=timeout, transport=transport)

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("AsyncGatewayClient is closed.")

    async def _check_response(self, response: httpx.Response) -> None:
        if response.status_code >= 400:
            await response.aread()
            raise _error_from_response(response)

    async def create_chat_completion(
        self,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> ChatCompletion:
        """Create one non-streaming chat completion."""
        self._ensure_open()
        if payload.get("stream"):
            raise ValueError("Use stream_chat_completion for streaming requests.")
        try:
            response = await self._http.post(
                f"{self._base_url}/v1/chat/completions",
                json=dict(payload),
                headers=_request_headers(
                    self._api_key,
                    idempotency_key=idempotency_key,
                    extra_headers=extra_headers,
                ),
            )
            await self._check_response(response)
        except httpx.HTTPError as exc:
            raise GatewayConnectionError("The gateway request could not be completed.") from exc
        try:
            return ChatCompletion.model_validate(response.json())
        except (ValueError, TypeError) as exc:
            raise GatewayProtocolError(
                "The gateway returned an invalid chat completion response."
            ) from exc

    async def list_models(
        self,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> ModelList:
        """List models configured and permitted for the API key's team."""
        self._ensure_open()
        try:
            response = await self._http.get(
                f"{self._base_url}/v1/models",
                headers=_request_headers(self._api_key, extra_headers=extra_headers),
            )
            await self._check_response(response)
        except httpx.HTTPError as exc:
            raise GatewayConnectionError("The gateway request could not be completed.") from exc
        try:
            return ModelList.model_validate(response.json())
        except (ValueError, TypeError) as exc:
            raise GatewayProtocolError(
                "The gateway returned an invalid model list response."
            ) from exc

    async def stream_chat_completion(
        self,
        payload: Mapping[str, Any],
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream parsed chat-completion events as an async iterator."""
        self._ensure_open()
        stream_payload = dict(payload)
        stream_payload["stream"] = True
        try:
            async with self._http.stream(
                "POST",
                f"{self._base_url}/v1/chat/completions",
                json=stream_payload,
                headers=_request_headers(
                    self._api_key,
                    extra_headers=extra_headers,
                ),
            ) as response:
                await self._check_response(response)
                async for data in aiter_sse_data(response):
                    event = _stream_event(data)
                    if event is None:
                        break
                    yield event
        except httpx.HTTPError as exc:
            raise GatewayConnectionError("The gateway stream was interrupted.") from exc

    async def close(self) -> None:
        """Close the connection pool if the client created it."""
        if not self._closed and self._owns_client:
            await self._http.aclose()
        self._closed = True

    async def __aenter__(self) -> "AsyncGatewayClient":
        self._ensure_open()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        await self.close()

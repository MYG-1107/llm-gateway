"""Application-level HTTP request limits."""

from starlette.responses import JSONResponse


class RequestBodyTooLarge(Exception):
    """Raised when a streamed request body exceeds the configured maximum."""


class RequestBodyLimitMiddleware:
    """Reject oversized HTTP bodies using both declared and streamed byte counts."""

    def __init__(self, app, max_body_bytes: int) -> None:
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive.")
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def _respond(
        self,
        scope,
        receive,
        send,
        *,
        status_code: int,
        code: str,
        message: str,
    ) -> None:
        response = JSONResponse(
            status_code=status_code,
            content={"error": {"code": code, "message": message}},
        )
        await response(scope, receive, send)

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        raw_length = headers.get(b"content-length")
        if raw_length is not None:
            try:
                content_length = int(raw_length)
            except (TypeError, ValueError):
                await self._respond(
                    scope,
                    receive,
                    send,
                    status_code=400,
                    code="invalid_content_length",
                    message="The Content-Length header is invalid.",
                )
                return
            if content_length < 0:
                await self._respond(
                    scope,
                    receive,
                    send,
                    status_code=400,
                    code="invalid_content_length",
                    message="The Content-Length header is invalid.",
                )
                return
            if content_length > self.max_body_bytes:
                await self._respond(
                    scope,
                    receive,
                    send,
                    status_code=413,
                    code="request_body_too_large",
                    message="The request body exceeds the configured size limit.",
                )
                return

        received_bytes = 0
        response_started = False

        async def limited_receive():
            nonlocal received_bytes
            message = await receive()
            if message.get("type") == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.max_body_bytes:
                    raise RequestBodyTooLarge()
            return message

        async def tracked_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except RequestBodyTooLarge:
            if response_started:
                raise
            await self._respond(
                scope,
                receive,
                send,
                status_code=413,
                code="request_body_too_large",
                message="The request body exceeds the configured size limit.",
            )

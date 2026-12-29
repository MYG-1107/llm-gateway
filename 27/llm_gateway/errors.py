"""Public exception types raised by the Python client."""

from typing import Any


class GatewayError(Exception):
    """Base class for client-side gateway errors."""


class GatewayConnectionError(GatewayError):
    """The gateway could not be reached or the connection was interrupted."""


class GatewayProtocolError(GatewayError):
    """The gateway returned a response that did not match the documented protocol."""


class GatewayAPIError(GatewayError):
    """An HTTP or streamed API error returned by the gateway."""

    def __init__(
        self,
        *,
        message: str,
        status_code: int | None = None,
        error: str | None = None,
        body: Any = None,
    ) -> None:
        self.status_code = status_code
        self.error = error
        self.message = message
        self.body = body
        prefix = (
            f"Gateway API error ({status_code})"
            if status_code is not None
            else "Gateway API error"
        )
        super().__init__(f"{prefix}: {message}")

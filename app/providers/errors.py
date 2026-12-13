"""Provider errors with stable, safe gateway representations."""


class ProviderError(Exception):
    """Base class for provider failures safe to translate at the API boundary."""

    http_status_code = 502
    error_type = "provider_error"
    error_code = "provider_error"
    public_message = "The upstream model provider could not complete the request."


class ProviderConfigurationError(ProviderError):
    http_status_code = 503
    error_type = "provider_configuration_error"
    error_code = "provider_not_configured"
    public_message = "The configured model provider is not ready."


class ProviderRateLimitError(ProviderError):
    http_status_code = 503
    error_type = "provider_rate_limited"
    error_code = "upstream_rate_limited"
    public_message = "The upstream model provider is temporarily rate-limited."


class ProviderUnavailableError(ProviderError):
    http_status_code = 502
    error_type = "provider_unavailable"
    error_code = "upstream_unavailable"
    public_message = "The upstream model provider is temporarily unavailable."


class ProviderRequestError(ProviderError):
    http_status_code = 400
    error_type = "invalid_request_error"
    error_code = "provider_rejected_request"
    public_message = (
        "The model provider rejected the request. Check the model and request parameters."
    )



class ProviderCircuitOpenError(ProviderUnavailableError):
    """Raised when every eligible provider route is blocked by its circuit breaker."""

    error_code = "circuit_breaker_open"
    public_message = "All configured model-provider routes are temporarily unavailable."

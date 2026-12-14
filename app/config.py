"""Environment-based application settings."""

from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "LLM Gateway"
    app_env: str = "development"
    log_level: str = "INFO"
    allowed_hosts: list[str] = Field(default_factory=lambda: ["*"])
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=10_485_760)
    hsts_enabled: bool = False

    otel_service_name: str = Field(default="llm-gateway", min_length=1, max_length=120)
    otel_exporter_otlp_endpoint: str | None = None
    otel_exporter_otlp_headers: SecretStr | None = None
    otel_trace_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    metrics_bearer_token: SecretStr | None = None

    default_provider: Literal["openai", "anthropic", "ollama"] = "openai"
    fallback_providers: list[Literal["openai", "anthropic", "ollama"]] = Field(
        default_factory=list
    )
    routing_strategy: Literal["priority", "lowest_cost", "lowest_latency"] = "priority"
    routing_latency_ewma_alpha: float = Field(default=0.2, gt=0, le=1)
    routing_failure_ewma_alpha: float = Field(default=0.2, gt=0, le=1)
    routing_observation_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    provider_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    provider_retry_attempts: int = Field(default=1, ge=0, le=5)
    provider_retry_base_seconds: float = Field(default=0.25, ge=0, le=30)
    provider_retry_max_seconds: float = Field(default=2.0, ge=0, le=60)
    circuit_breaker_failure_threshold: int = Field(default=5, ge=1, le=50)
    circuit_breaker_recovery_seconds: float = Field(default=30.0, gt=0, le=600)
    default_completion_max_tokens: int = Field(default=1024, gt=0, le=32768)
    budget_reservation_ttl_seconds: int = Field(default=600, gt=0, le=86400)
    idempotency_ttl_seconds: int = Field(default=86400, ge=60, le=604800)
    response_cache_enabled: bool = True
    response_cache_ttl_seconds: int = Field(default=300, ge=60, le=86400)
    response_cache_max_bytes: int = Field(default=262144, ge=1024, le=4194304)

    openai_api_key: SecretStr | None = None
    openai_model: str = Field(default="gpt-4o-mini", min_length=1)
    openai_base_url: str | None = None

    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = Field(default="claude-sonnet-5-5", min_length=1)
    anthropic_max_tokens: int = Field(default=1024, gt=0)

    ollama_base_url: str = Field(default="http://localhost:11434", min_length=1)
    ollama_model: str = Field(default="llama3.2", min_length=1)

    database_url: str = "sqlite+aiosqlite:///./llm_gateway.db"
    redis_url: str = "redis://localhost:6379/0"
    redis_key_prefix: str = "llm-gateway"
    admin_api_token: SecretStr | None = None

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        """Require explicit host and strong secret configuration in production."""
        if self.app_env.strip().lower() == "production":
            if not self.admin_api_token:
                raise ValueError("ADMIN_API_TOKEN is required in production.")
            admin_secret = self.admin_api_token.get_secret_value()
            if len(admin_secret) < 32 or admin_secret.lower().startswith(
                ("replace-", "change-", "example-", "your-")
            ):
                raise ValueError(
                    "ADMIN_API_TOKEN must be a non-placeholder secret "
                    "of at least 32 characters."
                )
            if not self.allowed_hosts or "*" in self.allowed_hosts:
                raise ValueError(
                    "ALLOWED_HOSTS must list explicit hostnames in production."
                )

            metrics_secret = (
                self.metrics_bearer_token.get_secret_value().strip()
                if self.metrics_bearer_token
                else ""
            )
            if metrics_secret and (
                len(metrics_secret) < 32
                or metrics_secret.lower().startswith(
                    ("replace-", "change-", "example-", "your-")
                )
            ):
                raise ValueError(
                    "METRICS_BEARER_TOKEN must be a non-placeholder secret "
                    "of at least 32 characters."
                )
        return self

    @property
    def has_openai_credentials(self) -> bool:
        """Return whether an OpenAI credential has been configured."""
        return bool(self.openai_api_key and self.openai_api_key.get_secret_value())

    @property
    def has_anthropic_credentials(self) -> bool:
        """Return whether an Anthropic credential has been configured."""
        return bool(self.anthropic_api_key and self.anthropic_api_key.get_secret_value())

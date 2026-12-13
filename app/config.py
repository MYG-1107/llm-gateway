"""Environment-based application settings."""

from pydantic import Field, SecretStr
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

    openai_api_key: SecretStr | None = None
    openai_model: str = Field(default="gpt-4o-mini", min_length=1)
    openai_base_url: str | None = None
    provider_timeout_seconds: float = Field(default=30.0, gt=0, le=300)

    @property
    def has_openai_credentials(self) -> bool:
        """Return whether an OpenAI credential has been configured."""
        return bool(self.openai_api_key and self.openai_api_key.get_secret_value())

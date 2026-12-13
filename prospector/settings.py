"""Environment secrets and runtime settings."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from prospector.models import Source


class ConfigError(ValueError):
    """Raised when configuration or required secrets are invalid or missing."""


class Settings(BaseSettings):
    """Application secrets loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    google_places_api_key: SecretStr | None = None
    pagespeed_api_key: SecretStr | None = None

    def validate_for_source(self, source: Source) -> None:
        """Ensure required API keys exist for the requested ingestion source."""
        if source in (Source.PLACES, Source.ALL):
            if self.google_places_api_key is None or not self.google_places_api_key.get_secret_value().strip():
                raise ConfigError(
                    "GOOGLE_PLACES_API_KEY is required when --source is 'places' or 'all'."
                )


def load_settings(*, env_file: str | None = ".env") -> Settings:
    """Load settings from environment and optional .env file."""
    return Settings(_env_file=env_file)

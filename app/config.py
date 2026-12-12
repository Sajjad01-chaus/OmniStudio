from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://studio:studio@localhost:5432/studio"
    redis_url: str = "redis://localhost:6379/0"
    groq_api_key: SecretStr = SecretStr("")
    groq_model: str = "openai/gpt-oss-20b"
    groq_vision_model: str = "qwen/qwen3.8-27b"
    demo_password: SecretStr = SecretStr("studio-demo")
    app_origin: str = "http://localhost:8000"
    mock_failures_enabled: bool = False
    ai_workspace_daily_limit: int = Field(default=30, ge=1)
    ai_global_daily_limit: int = Field(default=300, ge=1)
    dispatch_interval_seconds: int = Field(default=3, ge=1)
    publish_lease_seconds: int = Field(default=45, ge=5)
    publish_max_attempts: int = Field(default=4, ge=1)

    @model_validator(mode="after")
    def check_public_config(self) -> "Settings":
        self.app_origin = self.app_origin.rstrip("/")
        origin = urlsplit(self.app_origin)
        if origin.scheme not in {"http", "https"} or not origin.hostname or origin.path or origin.query or origin.fragment:
            raise ValueError("APP_ORIGIN must be an HTTP(S) origin")
        if origin.scheme == "https" and len(self.demo_password.get_secret_value()) < 12:
            raise ValueError("Set a DEMO_PASSWORD with at least 12 characters for HTTPS deployment")
        return self

    @property
    def sqlalchemy_url(self) -> str:
        for scheme in ("postgresql://", "postgres://"):
            if self.database_url.startswith(scheme):
                return self.database_url.replace(scheme, "postgresql+psycopg://", 1)
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()

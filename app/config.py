"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized settings for Tomato Live."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "Tomato Live"
    APP_ENV: str = "development"
    SECRET_KEY: str = "replace_with_secure_secret_key_32b"
    JWT_SECRET_KEY: str = "replace_with_secure_jwt_secret_32b"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    DATABASE_URL: str = "postgresql+psycopg://postgres:postgres@localhost:5432/tomato_live"
    REDIS_URL: str = "redis://localhost:6379/0"

    PAYMENT_WEBHOOK_SECRET: str = "whsec_aiopen_r2_test"
    WEBHOOK_TOLERANCE_SECONDS: int = 300

    ENABLE_EVAL_ENDPOINTS: bool = True

    DISPATCH_RADIUS_KM: float = 5.0
    MAX_DISPATCH_RADIUS_KM: float = 15.0
    OFFER_TIMEOUT_SECONDS: int = 30
    RIDER_OFFLINE_SECONDS: int = 60
    RIDER_LOCATION_PING_SECONDS: int = 5
    AVERAGE_RIDER_SPEED_KMH: float = 25.0

    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"
    CELERY_TASK_ALWAYS_EAGER: bool = False

    AI_API_KEY: str = ""
    AI_MODEL: str = ""

    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_REQUESTS: int = 200
    RATE_LIMIT_WINDOW_SECONDS: int = 60


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


settings = get_settings()

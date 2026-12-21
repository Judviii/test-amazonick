from datetime import timedelta

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    redis_url: str
    jwt_secret: str

    lease_ttl: timedelta = timedelta(seconds=60)
    crm_call_timeout: timedelta = timedelta(seconds=10)
    worker_concurrency: int = 25

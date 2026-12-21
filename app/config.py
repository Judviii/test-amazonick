from datetime import timedelta

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    redis_url: str
    jwt_secret: str = Field(min_length=32)  # HS256 needs at least 256 bits

    lease_ttl: timedelta = timedelta(seconds=60)
    crm_call_timeout: timedelta = timedelta(seconds=10)
    worker_concurrency: int = 25
    stream_block: timedelta = timedelta(seconds=1)

    @model_validator(mode="after")
    def lease_outlives_a_crm_call(self) -> "Settings":
        # A healthy worker must always finish its CRM call well before its lease
        # can be taken away; otherwise we would create ambiguity ourselves.
        if self.lease_ttl < 3 * self.crm_call_timeout:
            raise ValueError("lease_ttl must be at least 3x crm_call_timeout")
        return self

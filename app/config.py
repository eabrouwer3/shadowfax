"""Application settings, loaded from environment / .env."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Required
    anthropic_api_key: str = ""

    # Optional infra
    database_url: str | None = None
    regrid_api_token: str | None = None

    # Embeddings
    embeddings: str = "fastembed"  # "fastembed" | "voyage"
    voyage_api_key: str | None = None
    fastembed_model: str = "BAAI/bge-small-en-v1.5"  # 384-dim
    voyage_model: str = "voyage-3-lite"  # 512-dim

    # Deep-dive area
    priority_county: str = "Wasatch County, UT"

    # Models
    agent_model: str = "claude-sonnet-4-6"
    subtask_model: str = "claude-haiku-4-5"

    # Server
    port: int = 8000
    contact_email: str = "shadowfax@example.com"

    # Caching
    http_cache_ttl_seconds: int = 60 * 60 * 24 * 7  # 1 week for slow-moving public data

    @property
    def embedding_dim(self) -> int:
        return 512 if self.embeddings == "voyage" else 384

    @property
    def user_agent(self) -> str:
        # Many free public APIs (Nominatim, USGS) require a descriptive UA with contact info.
        return f"shadowfax-land-agent/0.1 ({self.contact_email})"

    @property
    def has_db(self) -> bool:
        return bool(self.database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()

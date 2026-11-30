"""Application settings, loaded from environment / .env."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Required
    anthropic_api_key: str = ""

    # Infra. Postgres is required for memory, auth and conversations.
    database_url: str | None = None
    regrid_api_token: str | None = None
    # Free key from https://api.census.gov/data/key_signup.html (required since May 2026).
    census_api_key: str | None = None

    # Embeddings
    embeddings: str = "fastembed"  # "fastembed" | "voyage"
    voyage_api_key: str | None = None
    fastembed_model: str = "BAAI/bge-small-en-v1.5"  # 384-dim
    voyage_model: str = "voyage-3-lite"  # 512-dim

    # Deep-dive area
    priority_county: str = "Wasatch County, UT"

    # Models: the main agent and the cheap subtask/specialist model.
    agent_model: str = "claude-sonnet-5-5"
    subtask_model: str = "claude-haiku-5-5"
    agent_effort: str = "medium"
    # Ordinance research (livestock/zoning questions) uses web search; it runs on
    # the agent model at low effort.
    research_effort: str = "low"

    # Auth / email
    app_base_url: str = "http://localhost:8000"
    # Comma-separated emails allowed to sign in. When set, all of them share one
    # household. When empty, anyone can sign in and gets their own household.
    allowed_emails: str = ""
    resend_api_key: str | None = None
    email_from: str = "Shadowfax <shadowfax@example.com>"
    # Local development only: return the magic link in the API response
    # instead of emailing it. Never enable in production.
    dev_login: bool = False
    session_days: int = 30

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
        return f"shadowfax-home-agent/0.2 ({self.contact_email})"

    @property
    def has_db(self) -> bool:
        return bool(self.database_url)

    @property
    def allowed_email_list(self) -> list[str]:
        return [e.strip().lower() for e in self.allowed_emails.split(",") if e.strip()]

    @property
    def secure_cookies(self) -> bool:
        return self.app_base_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()

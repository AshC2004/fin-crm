"""Application settings — env-driven, fail fast on unsafe production config."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CRM_", env_file=".env", extra="ignore")

    # Owner DSN: migrations + auth bootstrap only
    database_url: str = "postgresql+psycopg://crm:crm@localhost:5432/fin_crm"
    # Request DSN: non-owner role, RLS enforced (never bypass)
    app_database_url: str = "postgresql+psycopg://crm_app:crm_app@localhost:5432/fin_crm"
    # Required — no default: a known signing key in a public repo is a forgeable token.
    jwt_secret: str
    jwt_ttl_minutes: int = 60
    bcrypt_rounds: int = 12
    # Agent LLM (OpenAI-compatible endpoint; Groq works out of the box)
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_api_key: str = ""
    llm_model: str = "llama-3.3-70b-versatile"
    llm_timeout_seconds: float = 20.0
    # Gate threshold: 0.40 keeps the easy labeled subset perfect (100% recall,
    # 0% false serves). Hard-subset limits are measured and documented, not
    # hidden: lexical gates cannot see status-flip fabrications or heavy
    # paraphrase; the review path (refused drafts retained in audit_log) owns those.
    groundedness_threshold: float = 0.4


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if len(s.jwt_secret) < 32:
        raise ValueError(
            "CRM_JWT_SECRET must be set to at least 32 characters "
            '(generate: python -c "import secrets; print(secrets.token_urlsafe(48))")'
        )
    return s
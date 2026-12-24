"""Application settings loaded from environment variables (and an optional .env file).

All configuration is centralised here so every service reads the same, validated values.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Root .env is used when running from backend/ locally; inside Docker the
        # variables are injected by docker compose and no file is needed.
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "JALNIVA"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "staging", "production"] = "development"
    debug: bool = False

    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    postgres_host: str = "localhost"
    postgres_port: int = 5433
    postgres_db: str = "jalniva"
    postgres_user: str = "jalniva"
    postgres_password: str = "jalniva"
    # Small pool: the app is expected to run on a 12 GB RAM laptop.
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_connect_timeout_s: int = 5

    redis_url: str = "redis://localhost:6380/0"
    redis_timeout_s: float = 2.0

    # --- M02 authentication ---
    jwt_secret: str = DEV_JWT_SECRET
    jwt_issuer: str = "jalniva"
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 7
    refresh_cookie_name: str = "jalniva_refresh"
    # Secure cookies need HTTPS; forced on outside development/test.
    cookie_secure: bool = False
    invitation_ttl_hours: int = 72
    login_max_failures: int = 5
    login_lockout_minutes: int = 15

    # --- M04 data acquisition ---
    storage_dir: str = "../datasets/storage"
    max_upload_mb: int = 500
    http_timeout_s: float = 60.0
    # Per-provider host allow-list for authorised URL downloads, e.g.
    # "isro_bhuvan:bhuvan-app1.nrsc.gov.in,cgwb:cgwb.gov.in". Empty = uploads only.
    authorized_download_hosts: str = ""

    # --- M05+ processing ---
    # "thread": background worker threads; "inline": run inside the request (tests, CLI).
    processing_mode: Literal["thread", "inline"] = "thread"
    processing_workers: int = 1  # rasters are memory-heavy; one worker suits 12 GB RAM
    recover_jobs_on_startup: bool = True
    # Whole-raster hydrology (PySheds) holds several grids in memory; refuse larger DEMs.
    max_hydrology_cells: int = 40_000_000

    # --- M34 assistant ---
    # "none": deterministic answers only (default). "ollama": a local model through Ollama.
    # "openai_compatible": any server with /v1/chat/completions (local or hosted).
    # A language model only routes ambiguous questions and rephrases verified facts; it never
    # computes results, and an answer it writes is discarded if verification fails.
    llm_provider: Literal["none", "ollama", "openai_compatible"] = "none"
    llm_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen2.5:3b"
    llm_api_key: str = ""
    llm_timeout_s: float = 30.0
    rag_chunk_chars: int = 900
    rag_top_k: int = 5

    @model_validator(mode="after")
    def _production_safety(self) -> "Settings":
        if self.environment in ("staging", "production"):
            if self.jwt_secret == DEV_JWT_SECRET or len(self.jwt_secret) < 32:
                raise ValueError("JWT_SECRET must be set to a random value of 32+ characters")
            self.cookie_secure = True
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()

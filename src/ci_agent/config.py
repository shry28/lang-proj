"""Application settings loaded from environment variables / .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM
    llm_provider: Literal["mock", "gemini"] = "mock"
    llm_model: str = "gemini-2.5-flash"
    gemini_api_key: str = ""

    # Database (Postgres recommended for durable production; SQLite for zero-Docker quickstart)
    database_url: str = "sqlite:///./ci_agent.db"

    # Sandbox
    sandbox_backend: Literal["auto", "docker", "local"] = "auto"
    sandbox_docker_image: str = "python:3.12-slim"
    sandbox_timeout_seconds: int = Field(default=60, ge=5, le=300)

    # Budgets & retries
    max_retries: int = Field(default=3, ge=0, le=10)
    token_budget: int = Field(default=25_000, ge=100)
    cost_budget_usd: float = Field(default=0.25, ge=0.0)

    # Langfuse
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_prompt_label: str = "production"
    local_trace_path: Path = Path("traces/langfuse_fallback.jsonl")

    # GitHub
    github_token: str = ""
    github_webhook_secret: str = "dev-webhook-secret"
    github_dry_run: bool = True

    # API
    api_host: str = "127.0.0.1"
    api_port: int = 8000

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith(("postgres://", "postgresql://"))

    @property
    def has_langfuse(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

"""Central application configuration, loaded from environment variables / .env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """All runtime configuration. Secrets use SecretStr so they never print in logs."""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "DataSentinel AI"
    app_env: str = "development"
    debug: bool = False

    # Auth
    secret_key: SecretStr = SecretStr("dev-only-insecure-key")
    access_token_expire_minutes: int = 60

    # Database
    database_url: str = "sqlite:///./datasentinel.db"

    # LLM
    llm_provider: Literal["gemini", "openai", "none"] = "none"
    gemini_api_key: Optional[SecretStr] = None
    gemini_model: str = "gemini-2.5-flash"
    openai_api_key: Optional[SecretStr] = None
    openai_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.1
    llm_timeout_seconds: int = 60

    # RAG
    chroma_persist_dir: str = "./chroma_store"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"  # or "hashing" (offline, lexical)
    rag_chunk_chars: int = 900
    rag_chunk_overlap: int = 100
    rag_top_k: int = 5
    documents_dir: str = "./documents/uploads"

    # Airflow
    airflow_enabled: bool = False
    airflow_base_url: str = "http://localhost:8080"
    airflow_username: str = "airflow"
    airflow_password: Optional[SecretStr] = None

    # Notifications (in-app is always on; email/webhook are optional and configured here, never in the UI)
    email_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: Optional[SecretStr] = None
    smtp_from: str = "datasentinel@localhost"
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_timeout_seconds: int = 10
    notify_webhook_url: Optional[SecretStr] = None   # e.g. a Slack/Teams incoming webhook; may contain a token
    app_base_url: str = "http://localhost:8000"      # used to build links in emails

    # Default monitoring thresholds (pipelines may override)
    record_drop_high_pct: float = 25.0
    record_drop_medium_pct: float = 10.0
    duration_increase_pct: float = 100.0
    zscore_threshold: float = 3.0

    # Data-quality rule engine: our pandas implementation, or Great Expectations (same rules, same results format)
    quality_engine: Literal["pandas", "great_expectations"] = "pandas"

    # Workflow / sandbox
    workflow_max_retries: int = 2
    workspace_dir: str = "./pipelines/workspace"   # where the simulator's "deployed" SQL lives
    data_dir: str = "./data"                       # demo data and simulated run outputs
    sim_n_sales: int = 5000
    sim_task_timeout: float = 2.0
    rate_limit_auth_per_min: int = 10
    rate_limit_run_per_min: int = 30
    checkpoint_db: str = "./checkpoints.db"   # LangGraph checkpoints (workflow state survives restarts)
    sandbox_timeout_seconds: int = 30

    def llm_api_key_configured(self) -> bool:
        """True if the active provider has a key. Never returns the key itself."""
        if self.llm_provider == "gemini":
            return self.gemini_api_key is not None and bool(self.gemini_api_key.get_secret_value())
        if self.llm_provider == "openai":
            return self.openai_api_key is not None and bool(self.openai_api_key.get_secret_value())
        return False

    def email_configured(self) -> bool:
        return self.email_enabled and bool(self.smtp_host)

    def webhook_configured(self) -> bool:
        return self.notify_webhook_url is not None and bool(self.notify_webhook_url.get_secret_value())

    def public_summary(self) -> dict[str, Any]:
        """Safe-to-expose settings view for the Settings page. Contains no secrets."""
        return {
            "environment": self.app_env,
            "llm_provider": self.llm_provider,
            "llm_model": {"gemini": self.gemini_model, "openai": self.openai_model}.get(
                self.llm_provider
            ),
            "llm_api_key_configured": self.llm_api_key_configured(),
            "notification_channels": {"in_app": True, "email": self.email_configured(), "webhook": self.webhook_configured(),
                                      "smtp_host": self.smtp_host if self.email_configured() else None},
            "quality_engine": self.quality_engine,
            "airflow_enabled": self.airflow_enabled,
            "airflow_base_url": self.airflow_base_url,
            "database_backend": self.database_url.split(":", 1)[0],
            "chroma_persist_dir": self.chroma_persist_dir,
            "embedding_model": self.embedding_model,
            "thresholds": {
                "record_drop_high_pct": self.record_drop_high_pct,
                "record_drop_medium_pct": self.record_drop_medium_pct,
                "duration_increase_pct": self.duration_increase_pct,
                "zscore_threshold": self.zscore_threshold,
            },
        }


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance (also usable as a FastAPI dependency)."""
    return Settings()

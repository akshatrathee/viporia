"""Shared settings loaded from environment variables."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # LiteLLM
    litellm_base_url: str = "http://localhost:4000"
    litellm_api_key: str = ""

    # Models
    model_enrichment: str = "qwen3:14b"
    model_linker: str = "qwen3:32b"
    model_toc: str = "qwen3:14b"
    model_orphan: str = "qwen3:32b"
    model_counter: str = "qwen3:32b"
    model_embed: str = "nomic-embed-text"
    model_query_fast: str = "qwen3:14b"
    model_query_reason: str = "qwen3:32b"

    # Qdrant
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333
    qdrant_collection: str = "viporia_chunks"
    qdrant_toc_collection: str = "viporia_toc"

    # Karakeep
    karakeep_api_url: str = ""
    karakeep_api_key: str = ""

    # Telegram
    telegram_bot_token: str = ""
    telegram_webhook_url: str = ""
    telegram_allowed_users: str = ""
    telegram_use_polling: bool = False

    # Vault
    vault_path: str = "/vault"
    vault_rclone_remote: str = "gdrive:VIPORIA-Vault"
    vault_sync_after_write: bool = True

    # Claude API
    anthropic_api_key: str = ""
    claude_weekly_budget_usd: float = 5.0

    # Pipeline
    pipeline_db_path: str = "/data/pipeline.db"
    pdf_inbox_path: str = "/pdf-inbox"
    whisper_model_size: str = "medium"
    link_confidence_threshold: float = 0.65
    orphan_recommendations_max: int = 5
    counter_signals_max: int = 3
    echo_chamber_threshold: float = 0.90
    web_search_max_results: int = 5

    # Service URLs
    karakeep_service_url: str = "http://viporia-karakeep:8000"
    youtube_service_url: str = "http://viporia-youtube:8000"
    pdf_service_url: str = "http://viporia-pdf:8000"
    url_service_url: str = "http://viporia-url:8000"
    enricher_service_url: str = "http://viporia-enricher:8000"
    embedder_service_url: str = "http://viporia-embedder:8000"
    linker_service_url: str = "http://viporia-linker:8000"
    toc_service_url: str = "http://viporia-toc:8000"
    orphan_service_url: str = "http://viporia-orphan:8000"
    counter_service_url: str = "http://viporia-counter:8000"
    vault_service_url: str = "http://viporia-vault:8000"
    reconciler_service_url: str = "http://viporia-reconciler:8000"

    @property
    def allowed_user_ids(self) -> list[int]:
        """Parse comma-separated Telegram user IDs."""
        if not self.telegram_allowed_users:
            return []
        return [int(x.strip()) for x in self.telegram_allowed_users.split(",") if x.strip()]


settings = Settings()

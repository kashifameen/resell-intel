"""Application configuration loaded from environment variables."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_domain: str = "deals.kashjelly.vip"
    public_base_url: str = "https://deals.kashjelly.vip"

    ingest_secret: str = "dev-ingest-secret"
    dashboard_auth_enabled: bool = False
    dashboard_password: str = ""
    session_secret: str = "dev-session-secret-change-me"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_report_model: str = "gemini-4-neon"

    default_min_roi_pct: float = 25.0
    default_min_net_profit_gbp: float = 15.0
    default_platform_fee_pct: float = 13.0
    default_shipping_gbp: float = 4.50
    default_ignored_channels: str = (
        "general,chat,off-topic,success,feedback,sneakers,trainers,footwear,shoes,boots,tickets,concerts,shows,events"
    )

    # Native Firebase Cloud Messaging (Admin SDK)
    firebase_service_account_path: str = "/app/firebase-service-account.json"

    # Free self-hosted ntfy on VPS (http://ntfy:80 over aio-vps_aio-net)
    ntfy_base_url: str = "http://ntfy:80"
    ntfy_public_url: str = "https://notify.kashjelly.vip"
    ntfy_topic: str = ""
    ntfy_token: str = ""

    # Optional free Telegram Bot notifications
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Auto-update & version metadata
    app_git_sha: str = "dev"
    version_file_path: str = "/app/data/version.json"
    update_trigger_path: str = "/app/data/.update-requested"

    database_url: str = "sqlite:///./data/resell_intel.db"
    worker_concurrency: int = 4
    log_level: str = "INFO"

    @property
    def normalized_base_url(self) -> str:
        return self.public_base_url.rstrip("/")

    @property
    def ntfy_subscribe_url(self) -> str:
        if not self.ntfy_topic:
            return ""
        return f"{self.ntfy_public_url.rstrip('/')}/{self.ntfy_topic.lstrip('/')}"

    @property
    def firebase_configured(self) -> bool:
        return bool(self.firebase_service_account_path and Path(self.firebase_service_account_path).is_file())

    def read_version_info(self) -> dict[str, str]:
        path = Path(self.version_file_path)
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return {
                    "git_sha": str(data.get("git_sha") or self.app_git_sha)[:12],
                    "updated_at": str(data.get("updated_at") or "Live"),
                }
            except Exception:
                pass
        return {"git_sha": self.app_git_sha[:12], "updated_at": "Initial Deploy"}


@lru_cache
def get_settings() -> Settings:
    return Settings()

"""Shared pytest fixtures for Resell Intel UK tests."""

from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient

VPS_APP_DIR = Path(__file__).resolve().parents[1]
if str(VPS_APP_DIR) not in sys.path:
    sys.path.insert(0, str(VPS_APP_DIR))

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from app.config import Settings
from app.main import create_app


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_resell_intel.db"
    return Settings(
        app_domain="deals.kashjelly.vip",
        public_base_url="https://deals.kashjelly.vip",
        ingest_secret="super-secret-ingest-key",
        dashboard_auth_enabled=False,
        dashboard_password="",
        session_secret="test-session-secret-value",
        gemini_api_key="fake-gemini-key",
        gemini_model="gemini-3.5-flash-lite",
        gemini_report_model="gemini-4-neon",
        default_min_roi_pct=25.0,
        default_min_net_profit_gbp=15.0,
        default_platform_fee_pct=13.0,
        default_shipping_gbp=4.50,
        default_ignored_channels="general,chat,off-topic,sneakers,tickets",
        ntfy_base_url="http://ntfy:80",
        ntfy_public_url="https://notify.kashjelly.vip",
        ntfy_topic="resell-deals-test123",
        telegram_bot_token="123456:TESTTOKEN",
        telegram_chat_id="987654321",
        firebase_service_account_path="",
        version_file_path=str(tmp_path / "version.json"),
        update_trigger_path=str(tmp_path / ".update-requested"),
        database_url=f"sqlite:///{db_file}",
        worker_concurrency=1,
    )


@pytest.fixture()
def client(test_settings: Settings):
    app = create_app(custom_settings=test_settings)
    with TestClient(app) as test_client:
        yield test_client

"""Shared pytest fixtures for Resell Intel UK tests."""

from __future__ import annotations

import os
from pathlib import Path
import sys

import fastapi.dependencies.models
import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

VPS_APP_DIR = Path(__file__).resolve().parents[1]
if str(VPS_APP_DIR) not in sys.path:
    sys.path.insert(0, str(VPS_APP_DIR))

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from app import security
from app.config import Settings
from app.main import create_app

security._SCRYPT_N, security._SCRYPT_P = 2**8, 1  # nearly every test signs in; tests/test_security.py checks the real cost


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """A test that forgets to stub a sender or a reader must not reach the internet. Google's library brings a web client of its
    own (httpx2): with only httpx refused, a worker still asked Gemini with a made-up key."""
    for web in (httpx, httpx2):
        def refuse(request, web=web):
            raise web.ConnectError(f"tests may not reach {request.url.host}", request=request)

        async def refuse_async(self, request, refuse=refuse):
            refuse(request)

        monkeypatch.setattr(web.AsyncHTTPTransport, "handle_async_request", refuse_async)
        monkeypatch.setattr(web.HTTPTransport, "handle_request", lambda self, request, refuse=refuse: refuse(request))


@pytest.fixture(autouse=True)
def _let_old_apps_go():
    """FastAPI remembers every function an app is built from, and with it the whole app. The live server has one; the tests make
    hundreds, and going through them all took Python up to 3 seconds at a time, in whatever test was running."""
    yield
    for remembered in vars(fastapi.dependencies.models).values():
        if hasattr(remembered, "cache_clear"):
            remembered.cache_clear()


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_resell_intel.db"
    return Settings(
        app_domain="deals.kashjelly.vip",
        public_base_url="https://deals.kashjelly.vip",
        ingest_secret="super-secret-ingest-key",
        radar_feed_issue=0,  # never poll GitHub from tests
        backlog_min_priority=0,  # older tests queue plain sample posts
        fast_price_enabled=False,  # tests of the AI route; the fast lane has its own tests
        sneaker_log_until="2099-12-31",  # the live log stopped on 28 Dec 2026, and its tests would have with it
        ai_web_search_enabled=True,  # off in production too (29 Dec); tests/test_no_web_search.py has the app without it
        deal_ai_enabled=True,  # the AI route still exists, but is off for channel posts in production
        alert_stock_check_enabled=False,  # no live shop requests from tests
        deal_feeds_enabled=False,  # no live feed reads from tests
        backlog_feed_issue=0,
        lego_hunt_feed_issue=0,
        tcgdex_enabled=False,
        ebay_page_reads=True, ebay_direct_fallback=True,  # existing tests exercise the VPS fallback path  # no live TCGdex calls from tests
        dashboard_auth_enabled=False,
        dashboard_password="",
        session_secret="test-session-secret-value",
        gemini_api_key="fake-gemini-key",
        gemini_extraction_model="gemini-3.5-flash-lite",
        gemini_research_model="gemini-3.8-flash",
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
        admin_email="admin@kashjelly.vip",
        admin_password="admin-pass-123",
        registration_invite_code="INVITE-2026",
        open_registration=False,  # invite-mode tests; public sign-up covered in test_public_browsing.py
        inbound_email_secret="inbound-webhook-secret",
        ms_client_id="ms-client-id",
        ms_client_secret="ms-client-secret",
        ms_redirect_uri="https://deals.kashjelly.vip/auth/microsoft/callback",
        token_encryption_key="",
        mail_poll_minutes=0,
        smtp_inbound_enabled=False,
        link_check_enabled=False,
        ai_monthly_budget_usd=0,  # no spend cap in tests (test_ai_budget.py covers it)
        ai_budget_month_overrides="",
    )


ADMIN_EMAIL = "admin@kashjelly.vip"
ADMIN_PASSWORD = "admin-pass-123"


@pytest.fixture(autouse=True)
def _fresh_sold_cache():
    from app.services import ebay_uk

    ebay_uk._SOLD_CACHE.clear()
    yield
    ebay_uk._SOLD_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_live_ebay_counts(monkeypatch):
    """Never hit live eBay for saturation counts in tests (simulates a rate-limited/blocked eBay)."""

    async def _blocked(query, **kwargs):
        return None, None

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_listing_counts", _blocked)

    async def _no_photos(urls, **kwargs):
        return []

    # Never download listing photos / marketplace pages in tests (bundle tests patch in their own)
    monkeypatch.setattr("app.services.research.fetch_listing_images", _no_photos)


def login(test_client: TestClient, email: str = ADMIN_EMAIL, password: str = ADMIN_PASSWORD) -> TestClient:
    resp = test_client.post("/login", data={"email": email, "password": password, "next_url": "/"}, follow_redirects=False)
    assert resp.status_code == 303, resp.text
    return test_client


def register_user(app, email: str, password: str = "second-pass-123") -> TestClient:
    """Register a second user (invite code) on the same app and return a logged-in client for them."""
    other = TestClient(app)
    resp = other.post(
        "/register",
        data={"email": email, "password": password, "display_name": email.split("@")[0], "invite_code": "INVITE-2026"},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text
    return other


@pytest.fixture()
def app(test_settings: Settings):
    return create_app(custom_settings=test_settings)


@pytest.fixture()
def anon_client(app):
    # No lifespan context: avoids starting a second worker pool on another event loop when used beside `client`
    return TestClient(app)


@pytest.fixture()
def client(app):
    """Logged-in admin client (admin is bootstrapped from ADMIN_EMAIL/ADMIN_PASSWORD)."""
    with TestClient(app) as test_client:
        login(test_client)
        yield test_client

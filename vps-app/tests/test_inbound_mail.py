"""Built-in SMTP receipt inbox, Gmail forwarding verification, and the admin Integrations page."""

from __future__ import annotations

import smtplib
import time
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import IntegrationSecret, LedgerEntry, User
from tests.conftest import login, register_user
from tests.test_mail import FakeExtractor


def _token(app, email="admin@kashjelly.vip") -> str:
    with app.state.session_factory() as db:
        return db.execute(select(User.forwarding_token).where(User.email == email)).scalar_one()


def _wait_for(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture()
def smtp_app(test_settings):
    extractor = FakeExtractor()
    settings = test_settings.model_copy(update={"smtp_inbound_enabled": True, "smtp_inbound_host": "127.0.0.1", "smtp_inbound_port": 0, "smtp_inbound_max_mb": 1})
    app = create_app(custom_settings=settings, custom_order_extractor=extractor)
    with TestClient(app) as web:
        login(web)
        yield app, web, extractor


def _receipt(to: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = "Argos <orders@argos.co.uk>"
    msg["To"] = to
    msg["Subject"] = "Your Argos order ARG-1001"
    msg["Message-ID"] = "<argos-smtp-1@argos.co.uk>"
    msg.set_content("LEGO 10311 x2 £27.99")
    return msg


def test_smtp_receipt_lands_in_ledger_and_unknown_mailboxes_are_refused(smtp_app):
    app, web, extractor = smtp_app
    port = app.state.smtp_server.port
    assert port and web.get("/health").json()["inbound_smtp_listening"] is True
    address = f"{_token(app)}@orders.kashjelly.vip"

    with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
        smtp.send_message(_receipt(address))
        with pytest.raises(smtplib.SMTPRecipientsRefused):
            smtp.send_message(_receipt("nobody@orders.kashjelly.vip"))
        with pytest.raises(smtplib.SMTPRecipientsRefused):  # not an open relay
            smtp.send_message(_receipt("victim@gmail.com"))

    def ledger_rows():
        with app.state.session_factory() as db:
            return db.execute(select(LedgerEntry).where(LedgerEntry.source == "email")).scalars().all()

    assert _wait_for(lambda: len(ledger_rows()) == 1)
    assert ledger_rows()[0].retailer == "Argos"
    with app.state.session_factory() as db:
        assert db.execute(select(User).where(User.email == "admin@kashjelly.vip")).scalar_one().last_inbound_at is not None

    # same Message-ID again is deduplicated
    with smtplib.SMTP("127.0.0.1", port, timeout=5) as smtp:
        smtp.send_message(_receipt(address))
    time.sleep(0.3)
    assert len(ledger_rows()) == 1 and extractor.calls == 1


def test_smtp_rejects_oversize_messages(smtp_app):
    app, _, extractor = smtp_app
    msg = _receipt(f"{_token(app)}@orders.kashjelly.vip")
    msg.set_content("x" * (1024 * 1024 + 10))
    with smtplib.SMTP("127.0.0.1", app.state.smtp_server.port, timeout=5) as smtp:
        with pytest.raises(smtplib.SMTPException):
            smtp.send_message(msg)
    assert extractor.calls == 0


def test_gmail_forwarding_confirmation_is_shown_not_imported(smtp_app):
    app, web, extractor = smtp_app
    msg = EmailMessage()
    msg["From"] = "Gmail Team <forwarding-noreply@google.com>"
    msg["To"] = f"{_token(app)}@orders.kashjelly.vip"
    msg["Subject"] = "(#123456789) Gmail Forwarding Confirmation - Receive Mail from kash@gmail.com"
    msg.set_content("Confirmation code: 123456789\n\nhttps://mail-settings.google.com/mail/vf-abc123-def")
    with smtplib.SMTP("127.0.0.1", app.state.smtp_server.port, timeout=5) as smtp:
        smtp.send_message(msg)

    assert _wait_for(lambda: "123456789" in web.get("/settings").text)
    page = web.get("/settings").text
    assert "https://mail-settings.google.com/mail/vf-abc123-def" in page
    assert extractor.calls == 0


def test_webhook_path_shares_the_pipeline(test_settings):
    extractor = FakeExtractor()
    app = create_app(custom_settings=test_settings, custom_order_extractor=extractor)
    web = TestClient(app)
    r = web.post(
        f"/api/inbound-email/{_token(app)}",
        headers={"X-Webhook-Secret": "inbound-webhook-secret"},
        json={"from": "forwarding-noreply@google.com", "subject": "(#555666777) Gmail Forwarding Confirmation", "text": "Confirmation code: 555666777"},
    )
    assert r.status_code == 202 and r.json()["status"] == "forwarding_verification"
    assert extractor.calls == 0


def test_integrations_admin_only_encrypted_and_live(client, app):
    bob = register_user(app, "bob@example.com")
    assert bob.get("/settings/integrations", follow_redirects=False).status_code == 303
    assert bob.post("/settings/integrations", data={"gemini_api_key": "evil"}, follow_redirects=False).status_code == 303

    settings = app.state.settings
    page = client.get("/settings/integrations")
    assert page.status_code == 200 and "Gemini API key" in page.text

    r = client.post("/settings/integrations", data={"gemini_api_key": "AIzaTEST-new-key-123", "ms_client_secret": ""})
    assert r.status_code == 200 and "Saved: gemini_api_key" in r.text
    assert "AIzaTEST-new-key-123" not in r.text  # write-only
    assert settings.gemini_api_key == "AIzaTEST-new-key-123"  # applied live
    assert settings.ms_client_secret == "ms-client-secret"  # blank kept the .env value
    with app.state.session_factory() as db:
        row = db.get(IntegrationSecret, "gemini_api_key")
        assert row is not None and "AIzaTEST" not in row.value_encrypted

    # survives restart: a new app on the same DB picks the override back up
    again = create_app(custom_settings=settings.model_copy(update={"gemini_api_key": "env-key"}))
    assert again.state.settings.gemini_api_key == "AIzaTEST-new-key-123"

    client.post("/settings/integrations", data={"clear_gemini_api_key": "1"})
    assert settings.gemini_api_key == app.state.env_integration_defaults["gemini_api_key"]


def test_microsoft_turns_on_without_restart(test_settings):
    app = create_app(custom_settings=test_settings.model_copy(update={"ms_client_id": "", "ms_client_secret": ""}))
    with TestClient(app) as web:
        login(web)
        assert web.get("/health").json()["microsoft_oauth_configured"] is False
        web.post("/settings/integrations", data={"ms_client_id": "abc-client", "ms_client_secret": "s3cret"})
        assert web.get("/health").json()["microsoft_oauth_configured"] is True
        r = web.get("/mail/microsoft/connect", follow_redirects=False)
        assert r.status_code == 303 and "client_id=abc-client" in r.headers["location"]

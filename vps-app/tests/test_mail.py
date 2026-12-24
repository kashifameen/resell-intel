"""Microsoft OAuth (sign-in + mail connect), token refresh, Graph sync dedup, and the forwarding webhook."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import Deal, LedgerEntry, OAuthMailAccount, ProcessedEmail, User, UserDealState
from tests.conftest import login


def _id_token(claims: dict) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


class FakeExtractor:
    """Stands in for gemini-3.5-flash-lite: retail receipts -> purchase; takeaways/bills -> not a purchase."""

    def __init__(self):
        self.calls = 0

    async def extract(self, email):
        self.calls += 1
        text = f"{email.subject} {email.body_text}".lower()
        if "deliveroo" in text or "council tax" in text:
            return {"is_retail_purchase": False}
        return {"is_retail_purchase": True, "retailer": "Argos", "order_number": "ARG-1001", "cashback_gbp": 2.5,
                "items": [{"title": "LEGO Botanicals Orchid", "sku": "10311", "quantity": 2, "unit_price_gbp": 27.99}]}


class MSMock:
    def __init__(self, email="admin@kashjelly.vip", oid="oid-admin"):
        self.email, self.oid = email, oid
        self.token_requests: list[dict] = []
        self.graph_requests = 0
        self.messages = [
            {"internetMessageId": "<argos-1@argos.co.uk>", "subject": "Your Argos order ARG-1001", "receivedDateTime": "2026-12-12T10:00:00Z",
             "from": {"emailAddress": {"name": "Argos", "address": "orders@argos.co.uk"}}, "body": {"contentType": "html", "content": "<p>LEGO 10311 x2 &pound;27.99</p>"}},
            {"internetMessageId": "<deliveroo-9@deliveroo.co.uk>", "subject": "Your Deliveroo order", "receivedDateTime": "2026-12-12T19:00:00Z",
             "from": {"emailAddress": {"name": "Deliveroo", "address": "noreply@deliveroo.co.uk"}}, "body": {"contentType": "text", "content": "Pizza £18"}},
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/v2.0/token"):
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            n = len(self.token_requests)
            return httpx.Response(200, json={
                "access_token": f"access-{n}", "refresh_token": f"refresh-{n}", "expires_in": 3600,
                "id_token": _id_token({"oid": self.oid, "email": self.email, "name": "Kash"}),
            })
        if request.url.host == "graph.microsoft.com":
            self.graph_requests += 1
            assert request.headers["Authorization"].startswith("Bearer access-")
            assert "receivedDateTime ge" in request.url.params["$filter"]
            return httpx.Response(200, json={"value": self.messages})
        return httpx.Response(404)


@pytest.fixture()
def mail_app(test_settings):
    extractor = FakeExtractor()
    app = create_app(custom_settings=test_settings, custom_order_extractor=extractor)
    mock = MSMock()
    app.state.oauth_http_client = httpx.AsyncClient(transport=httpx.MockTransport(mock))
    return app, mock, extractor


def _follow_ms(client: TestClient, start_url: str):
    r = client.get(start_url, follow_redirects=False)
    assert r.status_code == 303
    loc = urlparse(r.headers["location"])
    assert loc.netloc == "login.microsoftonline.com" and loc.path == "/common/oauth2/v2.0/authorize"
    q = parse_qs(loc.query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["ms-client-id"]
    return q, client.get(f"/auth/microsoft/callback?code=auth-code&state={q['state'][0]}", follow_redirects=False)


def test_sign_in_with_microsoft_opens_the_linked_account_and_requires_invite_for_new(mail_app):
    app, mock, _ = mail_app
    owner = login(TestClient(app))
    asked = owner.post("/settings/microsoft/link", follow_redirects=False)
    state = parse_qs(urlparse(asked.headers["location"]).query)["state"][0]
    assert owner.get(f"/auth/microsoft/callback?code=c&state={state}", follow_redirects=False).headers["location"] == "/settings#account"
    mock.token_requests.clear()
    web = TestClient(app)
    q, cb = _follow_ms(web, "/auth/microsoft/login?next=/ledger")
    assert q["scope"] == ["openid profile email"]
    assert cb.status_code == 303 and cb.headers["location"] == "/ledger"
    assert web.get("/ledger").status_code == 200
    assert mock.token_requests[0]["code_verifier"] and mock.token_requests[0]["grant_type"] == "authorization_code"
    with app.state.session_factory() as db:
        assert db.execute(select(User.ms_oid).where(User.email == "admin@kashjelly.vip")).scalar_one() == "oid-admin"

    # Bad state is rejected
    assert "state+mismatch" in TestClient(app).get("/auth/microsoft/callback?code=x&state=forged", follow_redirects=False).headers["location"]

    mock.email, mock.oid = "newbie@outlook.com", "oid-new"
    _, cb_no_invite = _follow_ms(TestClient(app), "/auth/microsoft/login")
    assert cb_no_invite.headers["location"].startswith("/register?error=")
    fresh = TestClient(app)
    _, cb_invite = _follow_ms(fresh, "/auth/microsoft/login?invite=INVITE-2026")
    assert cb_invite.headers["location"] == "/"
    with app.state.session_factory() as db:
        assert db.execute(select(User).where(User.email == "newbie@outlook.com")).scalar_one().ms_oid == "oid-new"


def test_connect_mailbox_refresh_graph_sync_and_dedup(mail_app):
    app, mock, extractor = mail_app
    with app.state.session_factory() as db:
        db.add(Deal(id="orchid", title="LEGO Botanicals Orchid 10311", retailer="Argos", sku="10311", buy_price_gbp=27.99,
                    avg_sold_price_gbp=45.0, fee_amount_gbp=5.85, net_profit_gbp=6.66, net_roi_pct=23.8, qualified=False,
                    ingested_at=datetime(2026, 12, 12, 9, tzinfo=timezone.utc)))
        db.commit()

    web = login(TestClient(app))
    q, cb = _follow_ms(web, "/mail/microsoft/connect")
    assert "offline_access" in q["scope"][0] and "Mail.Read" in q["scope"][0]
    assert cb.headers["location"].startswith("/settings?mail=connected")

    with app.state.session_factory() as db:
        account = db.execute(select(OAuthMailAccount)).scalar_one()
        assert account.encrypted_access_token and "access-1" not in account.encrypted_access_token  # encrypted at rest
        assert "refresh-1" not in account.encrypted_refresh_token
        account.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)  # force refresh
        db.commit()

    r = web.post("/mail/sync")
    assert "2 new emails checked" in r.text and "1 purchase(s)" in r.text
    assert mock.token_requests[-1]["grant_type"] == "refresh_token"
    assert mock.token_requests[-1]["refresh_token"] == "refresh-1"

    with app.state.session_factory() as db:
        rows = db.execute(select(LedgerEntry)).scalars().all()
        assert len(rows) == 1
        e = rows[0]
        assert (e.deal_id, e.quantity_bought, e.actual_buy_gbp, e.cashback_earned_gbp, e.order_number, e.source) == (
            "orchid", 2, 27.99, 2.5, "ARG-1001", "email")
        assert e.internet_message_id == "<argos-1@argos.co.uk>"
        assert db.execute(select(UserDealState.status).where(UserDealState.deal_id == "orchid")).scalar_one() == "bought"
        processed = {p.internet_message_id: p.is_purchase for p in db.execute(select(ProcessedEmail)).scalars()}
        assert processed == {"<argos-1@argos.co.uk>": True, "<deliveroo-9@deliveroo.co.uk>": False}

    refreshes = len(mock.token_requests)
    calls = extractor.calls
    r2 = web.post("/mail/sync")
    assert "0 new emails checked" in r2.text
    assert len(mock.token_requests) == refreshes  # fresh token reused, no extra refresh
    assert extractor.calls == calls  # deduped by internetMessageId before any Gemini call
    with app.state.session_factory() as db:
        assert len(db.execute(select(LedgerEntry)).scalars().all()) == 1


def test_forwarding_webhook_secret_token_and_dedup(mail_app):
    app, _, _ = mail_app
    with app.state.session_factory() as db:
        token = db.execute(select(User.forwarding_token).where(User.is_admin.is_(True))).scalar_one()
    web = TestClient(app)
    body = {"message_id": "<fwd-1@gmail.com>", "from": "orders@argos.co.uk", "subject": "Argos order", "text": "LEGO 10311"}

    assert web.post(f"/api/inbound-email/{token}", json=body).status_code == 401
    assert web.post(f"/api/inbound-email/{token}", json=body, headers={"X-Webhook-Secret": "wrong"}).status_code == 401
    hdr = {"X-Webhook-Secret": "inbound-webhook-secret"}
    assert web.post("/api/inbound-email/unknowntoken", json=body, headers=hdr).status_code == 404

    ok = web.post(f"/api/inbound-email/{token}", json=body, headers=hdr)
    assert ok.status_code == 202 and ok.json()["ledger_rows"] == 1
    assert web.post(f"/api/inbound-email/{token}", json=body, headers=hdr).json() == {"status": "duplicate"}

    takeaway = {"message_id": "<fwd-2@gmail.com>", "from": "Deliveroo", "subject": "Your Deliveroo order", "html": "<b>Pizza</b>"}
    assert web.post(f"/api/inbound-email/{token}", json=takeaway, headers=hdr).json()["ledger_rows"] == 0
    with app.state.session_factory() as db:
        assert len(db.execute(select(LedgerEntry)).scalars().all()) == 1

    settings_html = login(TestClient(app)).get("/settings").text
    assert f"{token}@orders.kashjelly.vip" in settings_html and "Connect Microsoft Mailbox" in settings_html

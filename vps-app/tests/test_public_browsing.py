"""Guests browse the shared feed and reports read-only; saving anything sends them to sign up."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import AppSettings, Deal, User, UserDealState


def _deal(deal_id: str, owner_user_id=None, title="Pokemon 151 Booster Bundle") -> Deal:
    return Deal(
        id=deal_id, guild_name="UK Cooks", channel_name="tcg", channel_id="1", raw_text=title, title=title,
        retailer="Smyths", buy_url="https://example.com", buy_price_gbp=30.0, avg_sold_price_gbp=55.0,
        fee_pct_used=13.0, fee_amount_gbp=7.15, shipping_gbp=3.0, net_profit_gbp=14.85, net_roi_pct=49.5,
        qualified=True, owner_user_id=owner_user_id,
    )


def _seed(app) -> int:
    with app.state.session_factory() as db:
        admin = db.query(User).filter(User.is_admin.is_(True)).one()
        db.add(_deal("pub-1"))
        db.add(_deal("priv-1", owner_user_id=admin.id, title="Admin Private Shelf Scan"))
        db.commit()
        return admin.id


def test_guest_sees_shared_feed_but_not_private_scans(app):
    _seed(app)
    guest = TestClient(app)
    feed = guest.get("/")
    assert feed.status_code == 200
    assert "Pokemon 151 Booster Bundle" in feed.text
    assert "Admin Private Shelf Scan" not in feed.text
    assert "Sign up free" in feed.text and 'href="/register' in feed.text
    assert "hx-post=\"/deals/pub-1/status\"" not in feed.text
    assert guest.get("/reports/pub-1").status_code == 200
    assert guest.get("/reports/priv-1").status_code == 404
    # personal tabs need an account
    r = guest.get("/?filter=bought", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/register?next=")


def test_guest_browsing_persists_nothing(app):
    _seed(app)
    guest = TestClient(app)
    with app.state.session_factory() as db:
        before = db.query(AppSettings).count()
    guest.get("/")
    guest.get("/reports/pub-1")
    calc = guest.post("/reports/pub-1/payout", data={"cashback_pct": "10"})
    assert calc.status_code == 200 and "payout-matrix" in calc.text
    with app.state.session_factory() as db:
        assert db.query(AppSettings).count() == before
        assert db.query(UserDealState).count() == 0


def test_guest_save_actions_redirect_to_signup(app):
    _seed(app)
    guest = TestClient(app)
    htmx = guest.post(
        "/deals/pub-1/status", data={"status": "watching"},
        headers={"HX-Request": "true", "HX-Current-URL": "http://testserver/reports/pub-1"},
    )
    assert htmx.status_code == 200 and htmx.headers["HX-Redirect"] == "/register?next=/reports/pub-1"
    plain = guest.post("/deals/pub-1/bought", data={"actual_buy_gbp": "30"}, follow_redirects=False)
    assert plain.status_code == 303 and plain.headers["location"].startswith("/register?next=")
    for path in ("/ledger", "/scan", "/settings"):
        r = guest.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")


def test_open_registration_without_invite_returns_to_page(test_settings):
    app = create_app(custom_settings=test_settings.model_copy(update={"open_registration": True}))
    _seed(app)
    web = TestClient(app)
    page = web.get("/register?next=/reports/pub-1")
    assert 'name="invite_code"' not in page.text and 'value="/reports/pub-1"' in page.text
    bot = web.post("/register", data={"email": "bot@example.com", "password": "garden-shed-42", "website": "spam.example"})
    assert bot.status_code == 400
    ok = web.post(
        "/register", data={"email": "new@example.com", "password": "garden-shed-42", "next_url": "/reports/pub-1"},
        follow_redirects=False,
    )
    assert ok.status_code == 303 and ok.headers["location"] == "/reports/pub-1"
    saved = web.post("/deals/pub-1/status", data={"status": "watching"}, headers={"HX-Request": "true"})
    assert saved.status_code == 200 and "HX-Redirect" not in saved.headers


def test_health_reports_gemini_presence_only(client):
    body = client.get("/health").json()
    assert body["gemini_configured"] is True or body["gemini_configured"] is False
    assert all("key" not in k for k in body)


def test_hide_disqualified_toggle_is_remembered(app):
    _seed(app)
    with app.state.session_factory() as db:
        dq = _deal("dq-1", title="Overpriced Funko Pop Bundle")
        dq.qualified = False
        db.add(dq)
        db.commit()
    web = TestClient(app)
    assert "Overpriced Funko Pop Bundle" not in web.get("/").text  # winners first by default
    assert "Overpriced Funko Pop Bundle" in web.get("/?hide_dq=0").text
    assert "Overpriced Funko Pop Bundle" in web.get("/").text  # cookie remembers the choice
    hidden = web.get("/?hide_dq=1")
    assert "Overpriced Funko Pop Bundle" not in hidden.text and "Pokemon 151 Booster Bundle" in hidden.text
    assert "Overpriced Funko Pop Bundle" not in web.get("/").text  # cookie remembers
    assert "Overpriced Funko Pop Bundle" in web.get("/?filter=disqualified").text  # explicit tab still works
    assert "Overpriced Funko Pop Bundle" in web.get("/?hide_dq=0").text


def test_report_links_each_price_to_its_own_sale_or_marks_it_unverified(app):
    from app.models import SoldComp

    _seed(app)
    with app.state.session_factory() as db:
        db.add(SoldComp(deal_id="pub-1", marketplace="eBay UK", sold_date="10 Dec 2026", condition="New", price_gbp=54.0,
                        title="Pokemon 151 Booster Bundle sealed", url="https://www.ebay.co.uk/itm/306012345678"))
        db.add(SoldComp(deal_id="pub-1", marketplace="eBay UK", sold_date="Recent", condition="New", price_gbp=58.0,
                        title="151 bundle", url=""))
        db.commit()
    import re

    html = re.sub(r"(?s)<script.*?</script>", "", TestClient(app).get("/reports/pub-1").text)
    assert html.count(">View this sale ↗</a>") == 2 and html.count("https://www.ebay.co.uk/itm/306012345678") == 2 and "https://www.ebay.co.uk/itm/306012345678" in html
    assert "AI estimate · unverified" in html
    assert "Live Sold on eBay UK" not in html  # no more one-search-per-row links
    assert "_udlo=33" in html and "_udhi=77" in html  # single eBay link filtered to around the quoted £55

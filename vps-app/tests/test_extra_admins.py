"""ADMIN_EMAILS makes existing accounts admin without disturbing the first admin's shared channels."""

import asyncio

import httpx

from app.database import promote_extra_admins
from app.models import User
from app.services import notifier


def _users(app):
    with app.state.session_factory() as db:
        return {u.email: u.is_admin for u in db.query(User).all()}


def test_listed_accounts_become_admin_and_see_the_keys_page(app, client):
    from conftest import register_user

    second = register_user(app, "second@example.com")
    register_user(app, "third@example.com")
    settings = app.state.settings.model_copy(update={"admin_emails": " Second@Example.com , nobody@example.com"})
    assert client.get("/health").json()["admin_accounts"] == 1
    assert promote_extra_admins(app.state.session_factory, settings) == 1
    assert promote_extra_admins(app.state.session_factory, settings) == 0
    users = _users(app)
    assert users["second@example.com"] and not users["third@example.com"] and "nobody@example.com" not in users
    assert "CompsAPI key" in second.get("/settings/integrations").text
    assert client.get("/health").json()["admin_accounts"] == 2


def test_nothing_changes_when_unset(app):
    assert promote_extra_admins(app.state.session_factory, app.state.settings) == 0


def test_only_the_first_admin_uses_the_shared_alert_channels(app):
    from types import SimpleNamespace

    from conftest import register_user

    register_user(app, "second@example.com")
    promote_extra_admins(app.state.session_factory, app.state.settings.model_copy(update={"admin_emails": "second@example.com"}))
    topics = []

    settings = app.state.settings.model_copy(update={"ntfy_base_url": "https://ntfy.example", "ntfy_topic": "shared"})
    from app.models import Deal

    deal = Deal(id="d1", title="LEGO 75192", retailer="Argos", buy_price_gbp=50, avg_sold_price_gbp=100, fee_amount_gbp=10,
                shipping_gbp=4, net_profit_gbp=36, net_roi_pct=70, qualified=True)
    with app.state.session_factory() as db:
        admins = db.query(User).filter(User.is_admin.is_(True)).order_by(User.id).all()
        db.expunge_all()
    seen = []
    for user in admins:
        topics.clear()
        def handler(request):
            topics.append(request.url.path)
            return httpx.Response(200, json={})

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                await notifier.send_deal_notifications(deal, settings, session_factory=app.state.session_factory, user=user,
                                                       user_settings=SimpleNamespace(ntfy_topic=""), http_client=c)

        asyncio.run(go())
        seen.append(len(topics))
    assert seen[0] >= 1 and seen[1] == 0

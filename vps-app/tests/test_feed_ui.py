"""The deal feed: what the cards carry for the instant filters, dismissing, muting, logging a purchase, and new deals while it is open."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from conftest import register_user
from sqlalchemy import select

from app.models import Deal, LedgerEntry, MutedProduct, UserDealState
from app.services import mutes
from app.services.worker import dispatch_user_notifications, get_or_create_runtime_settings

NOW = datetime.now(timezone.utc)


def deal(deal_id: str, **kw) -> Deal:
    base = dict(id=deal_id, guild_name="G", channel_name="lego-deals", channel_id="1", raw_text="x", title="LEGO Icons Optimus Prime 10302",
                retailer="Smyths Toys", brand="LEGO", sku="10302", category="lego_toys", buy_url=f"https://www.smythstoys.com/uk/p/{deal_id}", buy_price_gbp=130.0,
                avg_sold_price_gbp=189.0, fee_amount_gbp=0.0, shipping_gbp=6.5, net_profit_gbp=52.5, net_roi_pct=40.4,
                qualified=True, ingested_at=NOW)
    base.update(kw)
    return Deal(**base)


def put(app, *deals: Deal) -> None:
    with app.state.session_factory() as db:
        db.add_all(deals)
        db.commit()


def titles(page: str) -> list[str]:
    return re.findall(r'data-deal="([^"]+)"', page)


# ---- the cards ------------------------------------------------------------------------------------------------------------------

def test_a_card_carries_what_the_filters_need(app, client):
    put(app, deal("a", sold_30d_count=14, confidence_score=88, price_confidence="high"))
    card = client.get("/").text
    assert re.search(r'data-net="52\.50" data-roi="40\.4" data-sold="14" data-pace="fast"\s+data-sure="88" data-level="high"', card)
    assert 'data-shop="Smyths Toys" data-category="lego_toys"' in card and f'data-at="{int(NOW.timestamp())}"' in card
    assert 'data-words="lego icons optimus prime 10302 lego 10302 smyths toys lego-deals"' in card
    for act in ("buy", "log", "dismiss", "listing", "watch", "mute"):
        assert f'data-act="{act}"' in card, act


def test_a_guests_card_has_no_buttons_that_need_an_account(app, anon_client):
    put(app, deal("a"))
    page = anon_client.get("/").text
    assert "Sign up free to save and log deals" in page and 'data-act="buy"' in page
    assert not any(f'data-act="{a}"' in page for a in ("log", "dismiss", "watch", "mute", "listing")) and "hx-post" not in page


def test_a_strangers_title_cannot_break_out_of_the_card(app, client):
    put(app, deal("a", title='"><img src=x onerror=alert(1)> LEGO 10302', retailer='A" onmouseover="x', channel_name="c'\"<b>"))
    for path in ("/", "/reports/a", "/log/a"):
        page = client.get(path).text
        assert "<img src=x" not in page and 'A" onmouseover' not in page, path


@pytest.mark.parametrize("sort,order", [("newest", ["n", "o", "s"]), ("speed", ["s", "o", "n"]), ("confidence", ["o", "s", "n"]),
                                        ("profit", ["s", "n", "o"]), ("roi", ["o", "s", "n"])])
def test_the_server_sorts_the_same_ways(app, client, sort, order):
    put(app,
        deal("n", title="LEGO Titanic 10294", sku="10294", ingested_at=NOW, sold_30d_count=None, confidence_score=0, net_profit_gbp=30, net_roi_pct=20),
        deal("o", title="Dyson Airwrap", sku="", ingested_at=NOW - timedelta(hours=1), sold_30d_count=5, confidence_score=90, net_profit_gbp=25, net_roi_pct=80),
        deal("s", title="Sony WH-1000XM6", sku="", ingested_at=NOW - timedelta(hours=2), sold_30d_count=40, confidence_score=50, net_profit_gbp=90, net_roi_pct=50))
    assert titles(client.get(f"/?sort={sort}").text) == order


def test_a_long_feed_says_there_is_more(app, client, monkeypatch):
    monkeypatch.setattr("app.routers.dashboard.FEED_SIZE", 3)
    put(app, *[deal(f"d{i}", title=f"LEGO Icons Set {10300 + i}", sku=str(10300 + i), ingested_at=NOW - timedelta(minutes=i)) for i in range(5)])
    page = client.get("/").text
    assert titles(page) == ["d0", "d1", "d2"] and 'data-more="1"' in page and "The first 3 are shown" in page
    assert 'data-more="0"' in client.get("/?q=10304").text and titles(client.get("/?q=10304").text) == ["d4"]


# ---- dismissing -----------------------------------------------------------------------------------------------------------------

def test_a_dismissed_deal_leaves_that_users_feed_only(app, client):
    put(app, deal("a"), deal("b", title="Dyson Airwrap", sku=""))
    assert client.post("/deals/a/status", data={"status": "passed"}).status_code == 200
    assert titles(client.get("/").text) == ["b"] and titles(client.get("/?filter=passed").text) == ["a"]
    assert '>Everything <small>1</small>' in client.get("/").text  # the counts are of what is on the feed
    assert sorted(titles(register_user(app, "bob@example.com").get("/").text)) == ["a", "b"]
    client.post("/deals/a/status", data={"status": "new"})
    assert sorted(titles(client.get("/").text)) == ["a", "b"]


# ---- muting ---------------------------------------------------------------------------------------------------------------------

def test_mute_takes_the_product_off_every_shops_card_and_unmute_brings_it_back(app, client):
    put(app, deal("a"), deal("b", retailer="Argos", title="LEGO Icons 10302 Optimus Prime Set", buy_url="https://www.argos.co.uk/p/2"), deal("c", title="LEGO Icons Titanic 10294", sku="10294"),
        deal("kept", retailer="Very", title="LEGO 10302 Optimus Prime", buy_url="https://www.very.co.uk/3"))
    client.post("/deals/kept/status", data={"status": "watching"})
    said = client.post("/deals/a/mute").json()
    assert sorted(said["dismissed"]) == ["a", "b"]
    assert titles(client.get("/?filter=passed").text) and "c" in titles(client.get("/").text) and not {"a", "b"} & set(titles(client.get("/").text))
    assert titles(client.get("/?filter=watching").text) == ["kept"]
    alerts = client.get("/alerts").text
    assert "LEGO Icons Optimus Prime 10302" in alerts and f'/mutes/{said["id"]}/delete' in alerts
    assert client.post("/deals/a/mute").json()["id"] == said["id"]  # a second press is not a second mute
    bob = register_user(app, "bob@example.com")
    assert set(titles(bob.get("/").text)) in ({"a", "c"}, {"b", "c"}, {"kept", "c"}) and "Optimus" not in bob.get("/alerts").text
    assert bob.post(f"/mutes/{said['id']}/delete").status_code == 404  # not theirs to lift
    assert client.post(f"/mutes/{said['id']}/delete", follow_redirects=False).status_code == 303
    assert client.post("/deals/kept/status", data={"status": "passed"}) and "Optimus Prime" not in client.get("/").text  # one card, dismissed as one
    client.post("/deals/kept/status", data={"status": "new"})
    assert "Optimus Prime" in client.get("/").text and "Optimus" not in client.get("/alerts").text


def test_a_muted_product_sends_that_user_no_alert_and_comes_back_after_30_days(app, client, monkeypatch):
    register_user(app, "bob@example.com")
    put(app, deal("a"))
    client.post("/deals/a/mute")
    put(app, deal("new", retailer="Argos", buy_url="https://www.argos.co.uk/p/9"))
    with app.state.session_factory() as db:
        fresh = db.get(Deal, "new")
        assert mutes.users_who_muted(db, fresh) == {1}
        db.commit()
        assert db.execute(select(UserDealState).where(UserDealState.deal_id == "new")).scalar_one().status == "passed"
        assert mutes.is_muted(db, 1, "LEGO Icons Optimus Prime 10302") and not mutes.is_muted(db, 2, "LEGO Icons Optimus Prime 10302")
        assert not mutes.is_muted(db, 1, "LEGO Icons Titanic 10294")
        later = NOW + timedelta(days=mutes.DAYS + 1)
        assert mutes.users_who_muted(db, fresh, now=later) == set() and mutes.current(db, 1, now=later) == []


def _alerted(app, monkeypatch, deal_id: str) -> list[int]:
    sent: list[int] = []

    async def fake(deal, settings, **kw):
        sent.append(kw["user"].id)
        return {"ntfy": True}

    async def in_stock(*a, **kw):
        return True

    monkeypatch.setattr("app.services.worker.send_deal_notifications", fake)
    monkeypatch.setattr("app.services.worker.still_buyable", in_stock)
    with app.state.session_factory() as db:
        for user_id in (1, 2):
            row = get_or_create_runtime_settings(db, app.state.settings, user_id)
            row.notify_high_roi = True
            row.min_roi_pct, row.min_net_profit_gbp = 10, 10
        db.commit()
        row = db.get(Deal, deal_id)
        db.expunge(row)
    asyncio.run(dispatch_user_notifications(row, app.state.settings, app.state.session_factory))
    return sorted(sent)


def test_the_worker_skips_whoever_muted_it(app, client, monkeypatch):
    register_user(app, "bob@example.com")
    put(app, deal("a"))
    both = _alerted(app, monkeypatch, "a")
    assert both == [1, 2]
    client.post("/deals/a/mute")
    put(app, deal("new", retailer="Argos", buy_url="https://www.argos.co.uk/p/9"))
    assert _alerted(app, monkeypatch, "new") == [2]
    monkeypatch.setattr("app.services.worker.users_who_muted", lambda db, d: 1 / 0)  # a broken table must not cost an alert
    assert _alerted(app, monkeypatch, "new") == [1, 2]


# ---- logging a purchase ---------------------------------------------------------------------------------------------------------

def test_the_purchase_form_is_filled_in_from_the_deal(app, client):
    put(app, deal("a", value_market_gbp=185.4, value_low_gbp=170.0, value_high_gbp=199.0))
    page = client.get("/log/a")
    assert page.headers["cache-control"] == "no-store" and "<html" in page.text and "Log purchase" in page.text
    part = client.get("/log/a", headers={"HX-Request": "true"}).text
    assert "<html" not in part
    for html in (page.text, part):
        assert 'name="title" maxlength="300" required value="LEGO Icons Optimus Prime 10302"' in html
        assert 'value="Smyths Toys"' in html and 'value="130.00"' in html and 'value="185.40"' in html


def test_saving_it_puts_it_in_holdings(app, client):
    put(app, deal("a"))
    form = {"title": "  Optimus   Prime ", "retailer": "Smyths", "quantity_bought": "2", "actual_buy_gbp": "120.5", "target_sell_gbp": "180", "cashback_earned_gbp": "4", "next": "/holdings"}
    sent = client.post("/deals/a/bought", data=form, headers={"HX-Request": "true"})
    assert sent.status_code == 200 and 'data-status="bought"' in sent.text  # from a window: the card, drawn anew
    again = client.post("/deals/a/bought", data=form, follow_redirects=False)
    assert again.status_code == 303 and again.headers["location"] == "/holdings"  # without scripts: on to the holdings
    with app.state.session_factory() as db:
        first = db.execute(select(LedgerEntry).order_by(LedgerEntry.id)).scalars().first()
        assert (first.title, first.retailer, first.quantity_bought, first.actual_buy_gbp, first.target_sell_gbp, first.cashback_earned_gbp) == ("Optimus Prime", "Smyths", 2, 120.5, 180.0, 4.0)
    assert "Optimus Prime" in client.get("/holdings").text


@pytest.mark.parametrize("field,value", [("actual_buy_gbp", "-5"), ("actual_buy_gbp", "nan"), ("target_sell_gbp", "inf"), ("actual_buy_gbp", "ten"),
                                         ("quantity_bought", "two"), ("quantity_bought", "100000"), ("cashback_earned_gbp", "9e99")])
def test_a_wrong_figure_is_refused_in_words_and_nothing_is_saved(app, client, field, value):
    put(app, deal("a"))
    reply = client.post("/deals/a/bought", data={"actual_buy_gbp": "100", field: value})
    assert reply.status_code == 400 and isinstance(reply.json()["detail"], str)
    with app.state.session_factory() as db:
        assert db.execute(select(LedgerEntry)).first() is None


@pytest.mark.parametrize("where", ["https://evil.example/", "//evil.example", "/ledger"])
def test_next_never_leaves_the_site(app, client, where):
    put(app, deal("a"))
    reply = client.post("/deals/a/bought", data={"actual_buy_gbp": "100", "next": where}, follow_redirects=False)
    assert reply.status_code == 200 and "location" not in reply.headers


def test_an_alerts_link_leads_through_signing_in_back_to_the_form(app, anon_client):
    put(app, deal("a"))
    reply = anon_client.get("/log/a", follow_redirects=False)
    assert reply.status_code == 303 and "next=" in reply.headers["location"] and quote("/log/a", safe="/") in reply.headers["location"].replace("%2F", "/")


def test_someone_elses_private_scan_cannot_be_logged_or_muted(app, client):
    put(app, deal("mine", owner_user_id=1))
    bob = register_user(app, "bob@example.com")
    assert client.get("/log/mine").status_code == 200
    assert bob.get("/log/mine").status_code == 404 and bob.post("/deals/mine/mute").status_code == 404
    with app.state.session_factory() as db:
        assert db.execute(select(MutedProduct)).first() is None


def test_signed_out_people_change_nothing(app, anon_client):
    put(app, deal("a"))
    for path in ("/deals/a/mute", "/deals/a/status", "/deals/a/bought", "/mutes/1/delete"):
        assert anon_client.post(path, data={"status": "passed"}, follow_redirects=False).status_code == 303, path
    with app.state.session_factory() as db:
        assert db.execute(select(MutedProduct)).first() is None and db.execute(select(UserDealState)).first() is None


# ---- new deals while the page is open -------------------------------------------------------------------------------------------

def test_new_deals_are_counted_since_the_page_was_drawn(app, client, anon_client):
    put(app, deal("old", ingested_at=NOW - timedelta(minutes=10)))
    register_user(app, "bob@example.com")
    since = re.search(r'data-newest="([^"]+)"', client.get("/").text).group(1)
    ask = lambda who=client: who.get("/feed/new", params={"since": since}).json()["count"]  # noqa: E731
    assert ask() == 0
    put(app, deal("w", title="LEGO Icons Titanic 10294", sku="10294"), deal("lost", title="Kettle", sku="", qualified=False), deal("gone", title="Sony WH-1000XM6", sku="", link_status="sold"), deal("priv", title="Dyson Airwrap", sku="", owner_user_id=2))
    assert ask() == 1 and ask(anon_client) == 1
    client.post("/deals/w/status", data={"status": "passed"})
    assert ask() == 0 and ask(anon_client) == 1
    assert client.get("/feed/new", params={"since": "yesterday"}).status_code == 400 and client.get("/feed/new").status_code == 400


# ---- alerts ---------------------------------------------------------------------------------------------------------------------

def test_an_address_never_breaks_the_buttons_of_an_ntfy_alert():
    from app.services.notifier import _ntfy_actions

    line = _ntfy_actions([("Buy", "https://shop.example/a,b;c?q=é&x=1%20"), ("Log purchase", "https://app/log/t1"), ("", ""), ("4", "https://x")])
    assert line == "view, Buy, https://shop.example/a%2Cb%3Bc?q=%C3%A9&x=1%20; view, Log purchase, https://app/log/t1; view, , "
    assert line.isascii()

"""The user, 26 Dec: "I've got a notification for Aloy & Varl vs. Shell-Walker & Sawtooth on the app but I can't access where those deals are stored".

The set stood on the app's own list of LEGO that retires soon, so the alert was a watchlist hit: a tap opened the shop. Nothing in the app said
where the alert was, and the feed hid the deal, because the set sells for less than it costs."""

import asyncio
import re
import sys
import types
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.models import Deal, DeviceToken, SentAlert, User, WatchItem
from app.services import notifier, sent_alerts
from app.services.watchlist import WatchHit
from conftest import login

HOME = "https://deals.kashjelly.vip"
ALOY = "LEGO Horizon Adventures Aloy & Varl vs. Shell-Walker & Sawtooth 77037"
SHOP = "https://www.lego.com/en-gb/product/aloy-varl-vs-shell-walker-sawtooth-77037"
POST = f"[Embed 1]\nTitle: {ALOY}\nURL: {SHOP}\nPrice: £23.99\nWas: £39.99\nRetailer: LEGO"
NOW = datetime.now(timezone.utc)


@pytest.fixture()
def phone(app, monkeypatch):
    """What reaches ntfy; ``phone.answer`` is the server's reply."""
    app.state.settings.ntfy_base_url, app.state.settings.ntfy_topic = "https://ntfy.example", "a-long-secret-topic-1234"
    phone = types.SimpleNamespace(got=[], answer=200)

    async def post(client, url, body, headers, links):
        phone.got.append({**headers, "body": body})
        return httpx.Response(phone.answer)

    monkeypatch.setattr(notifier, "_post_ntfy", post)
    return phone


def me(app):
    with app.state.session_factory() as db:
        return db.execute(select(User.id).order_by(User.id)).scalars().first()


def kept(app):
    with app.state.session_factory() as db:
        return db.execute(select(SentAlert).where(SentAlert.reached.is_(True)).order_by(SentAlert.id)).scalars().all()


def watch(app, **more):
    if more.get("source", "retiring") == "retiring":
        app.state.settings.long_term_holds_enabled = True
    with app.state.session_factory() as db:
        row = WatchItem(**{**dict(user_id=me(app), kind="sku", term="LEGO 77037", product_key="lego:77037", source="retiring", note=ALOY, target_price_gbp=27.99, rrp_gbp=39.99), **more})
        db.add(row)
        db.commit()
    app.state.worker_pool.watchlist.invalidate()


def posted(app, text=POST, url=SHOP):
    watchlist = app.state.worker_pool.watchlist
    asyncio.run(watchlist.send_all(watchlist.check(text, [url], "hotukdeals-lego-deals"), "LEGO"))


def checked(app, deal_id="aloy", **more):
    with app.state.session_factory() as db:
        db.add(Deal(**{**dict(id=deal_id, title=ALOY, retailer="Lego", buy_url="https://www.hotukdeals.com/deals/aloy-4800000", buy_price_gbp=23.99, avg_sold_price_gbp=25.77, net_profit_gbp=-6.07,
                              net_roi_pct=-25.3, fee_amount_gbp=3.35, shipping_gbp=4.5, qualified=False, price_basis="verified", comps_used=13, value_market_gbp=25.77, value_low_gbp=24.0, category="lego_toys", channel_name="hotukdeals-lego-deals", ingested_at=datetime.now(timezone.utc)), **more}))
        db.commit()


def page_of(client, address):
    reply = client.get(address.removeprefix(HOME))
    assert reply.status_code == 200
    return reply.text


def test_a_tap_on_the_alert_opens_it_in_the_app_with_the_shop_and_the_check(app, client, phone):
    login(client)
    watch(app)
    posted(app)
    alert, = phone.got
    assert alert["Title"].startswith("LONG-TERM HOLD: LEGO 77037") and ALOY in alert["body"]
    assert alert["Click"] == f"{HOME}/alerts/sent?show={kept(app)[0].id}" and f"view, Buy, {SHOP}" in alert["Actions"]  # the shop stays one tap away

    page = page_of(client, alert["Click"])
    first = page[page.index("data-shown"):]
    assert "The alert you opened" in first and "Shell-Walker &amp; Sawtooth 77037" in first and f'href="{SHOP}"' in first and "data-check" not in page
    assert page.count("<article") == 1  # not once more in the list below it

    checked(app)
    page = page_of(client, alert["Click"])
    assert 'href="/reports/aloy"' in page and "sells for about £25.77 (13 sales)" in re.sub(r"\s+", " ", page) and "a loss of £6.07 after fees and postage, so the feed does not show it" in page
    assert "It has sold out" not in page and client.get("/reports/aloy").status_code == 200
    with app.state.session_factory() as db:
        db.get(Deal, "aloy").link_status = "sold"
        db.commit()
    assert "It has sold out or ended since." in page_of(client, alert["Click"])


@pytest.fixture()
def push(app, monkeypatch):
    """What reaches the Android app."""
    sent = []
    make = types.SimpleNamespace
    fake = make(Message=make, Notification=make, AndroidConfig=make, AndroidNotification=make, send=lambda m, app=None: sent.append(m))
    monkeypatch.setitem(sys.modules, "firebase_admin", make(messaging=fake))
    monkeypatch.setitem(sys.modules, "firebase_admin.messaging", fake)
    monkeypatch.setattr(notifier, "_ensure_firebase_app", lambda path: object())
    with app.state.session_factory() as db:
        db.add(DeviceToken(token="t" * 40, user_id=me(app), platform="android"))
        db.commit()
    return sent


def test_the_phone_app_gets_the_same_page_and_the_shop_apart(app, push):
    checked(app, ingested_at=NOW - timedelta(days=3))
    watch(app)
    posted(app)
    data = push[0].data
    assert data["report_url"] == f"{HOME}/alerts/sent?show={kept(app)[0].id}" and data["buy_url"] == SHOP and all(isinstance(v, str) for v in data.values())
    assert "a loss of £6.07 if you sold it today" in push[0].notification.body  # the phone shows the first 240 letters only


def test_the_alert_says_what_the_app_already_knows_it_sells_for(app, phone):
    checked(app, ingested_at=NOW - timedelta(days=3), buy_price_gbp=20.0, net_profit_gbp=99.0, cashback_gbp=4.0)
    watch(app)
    posted(app)
    lines = phone.got[0]["body"].split("\n")
    # worked out for today's price, without the cashback on what was paid then
    assert lines[0] == ALOY and lines[1] == "Sells for about £25.77 on eBay now: a loss of £6.07 if you sold it today" and lines[2].startswith("40% under")


@pytest.mark.parametrize("more", [
    {"ingested_at": NOW - timedelta(days=20)}, {"price_basis": "estimate"}, {"title": "LEGO Horizon Adventures 77038 Other set"}, {"value_market_gbp": 0.0},
    {"title": "LEGO Horizon Adventures 77037 Aloy + 77038 Tallneck"}, {"title": "LEGO 77037 Display Plaque"}, {"bundle_items_json": '[{"title": "a"}, {"title": "b"}]'},
    {"model_used": "Saved price from 13 Dec (no new lookup)"}])
def test_an_old_or_unsure_price_or_another_product_is_not_named(app, phone, more):
    checked(app, **more)
    watch(app)
    posted(app)
    assert len(phone.got) == 1 and "on eBay now" not in phone.got[0]["body"]


def test_a_price_book_that_fails_does_not_stop_the_alert(app, phone, monkeypatch):
    monkeypatch.setattr(sent_alerts, "worth_today", lambda *a: 1 / 0)
    watch(app)
    posted(app)
    assert phone.got[0]["body"].startswith(f"{ALOY}\n40% under")


def test_an_alert_that_reached_nobody_is_not_on_the_list(app, client, phone):
    login(client)
    phone.answer = 500
    watch(app)
    posted(app)
    assert len(phone.got) == 1 and kept(app) == [] and "<article" not in client.get("/alerts/sent").text
    assert ALOY.replace("&", "&amp;") in page_of(client, phone.got[0]["Click"])  # the server may have passed it on all the same: it still opens


def test_no_two_alerts_ever_have_one_number(app, client, phone):
    login(client)
    phone.answer = 500
    watch(app)
    posted(app)
    phone.answer = 200
    watch(app, term="LEGO 10316", product_key="lego:10316", note="LEGO Icons 10316 Rivendell", target_price_gbp=400)
    posted(app, POST.replace(ALOY, "LEGO Icons 10316 Rivendell").replace("77037", "10316"), SHOP.replace("77037", "10316"))
    first, second = phone.got
    assert first["Click"] != second["Click"] and "Sawtooth" in page_of(client, first["Click"]).partition("data-shown")[2].partition("</article>")[0]
    with app.state.session_factory() as db:  # nor when the newest one was cleared away
        db.query(SentAlert).delete()
        db.commit()
    assert sent_alerts.keep(app.state.session_factory, me(app), "watchlist", "x", "") == 3


def test_one_that_was_stopped_half_way_is_kept(app, push, monkeypatch):
    """The app was updated while an alert was on its way: the phone had it, and the list did not."""
    app.state.settings.ntfy_base_url, app.state.settings.ntfy_topic = "https://ntfy.example", "a-long-secret-topic-1234"

    async def stopped(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(notifier, "_post_ntfy", stopped)
    watch(app)
    with pytest.raises(asyncio.CancelledError):
        posted(app)
    assert len(push) == 1 and len(kept(app)) == 1


def test_a_list_that_cannot_be_written_does_not_stop_the_alert(app, phone, monkeypatch):
    monkeypatch.setattr(sent_alerts, "_pairs", lambda links: 1 / 0)
    watch(app)
    posted(app)
    assert phone.got[0]["Click"] == SHOP and kept(app) == []


def test_one_message_about_many_names_them_all(app, client, phone):
    app.state.settings.long_term_holds_enabled = True
    login(client)
    hits = [WatchHit(n, me(app), f"LEGO {75400 + n}", 70.0, f"LEGO Star Wars {75400 + n} Café <b>", 69.0 + n, None, f"https://www.lego.com/p/{n}", "LEGO", "x", "retiring", rrp_gbp=100.0) for n in range(8)]
    asyncio.run(app.state.worker_pool.watchlist.send_all(hits, "LEGO"))
    alert, = phone.got
    assert alert["Title"].startswith("8 long-term holds") and "and 3 more" in alert["body"]
    assert client.get("/alerts/sent?q=café+75407").text.count("<article") == 1  # it is named in the list only
    page = page_of(client, alert["Click"])
    assert all(f'href="https://www.lego.com/p/{n}"' in page for n in range(8)) and "All 8 of them" in page and "<b>" not in page and "&lt;b&gt;: £69.00" in page
    assert kept(app)[0].shelf == "retiring" and "data-check" not in page


def test_a_deal_alert_is_kept_with_its_report(app, client, phone):
    login(client)
    checked(app, "etb", title="Pokemon 151 Elite Trainer Box", net_profit_gbp=31.0, qualified=True)
    with app.state.session_factory() as db:
        deal, user = db.get(Deal, "etb"), db.get(User, me(app))
        assert deal.comps == []  # read now: the session is closed when the alert is written
        db.expunge_all()
    assert asyncio.run(notifier.send_deal_notifications(deal, app.state.settings, session_factory=app.state.session_factory, user=user))["ntfy"]
    assert phone.got[0]["Click"].endswith("/reports/etb")  # as before: a deal's alert opens its report
    page = page_of(client, "/alerts/sent?shelf=deal")
    assert 'href="/reports/etb"' in page and "+£31" in page and "data-check" not in page and f"{HOME}/log/etb" in page
    phone.answer = 500
    asyncio.run(notifier.send_deal_notifications(deal, app.state.settings, session_factory=app.state.session_factory, user=user))
    assert len(kept(app)) == 1


def test_everyone_sees_their_own_alerts_only(app, client, anon_client, phone):
    watch(app)
    posted(app)
    number = kept(app)[0].id
    with app.state.session_factory() as db:
        other = User(email="bob@example.com", display_name="Bob", password_hash="x")
        db.add(other)
        db.commit()
        db.get(SentAlert, number).user_id = other.id
        db.commit()
    reply = anon_client.get(f"/alerts/sent?show={number}", follow_redirects=False)
    assert reply.status_code == 303 and reply.headers["location"] == f"/login?next=/alerts/sent?show={number}"
    login(client)
    page = page_of(client, f"/alerts/sent?show={number}")
    assert "data-show-gone" in page and "Sawtooth" not in page and "<article" not in page
    for odd in ("x", "-1", "9" * 40, "²", '"><script>x'):
        assert "data-show-gone" in client.get("/alerts/sent", params={"show": odd, "before": odd, "shelf": odd}).text
    assert "<script>x" not in client.get("/alerts/sent", params={"show": '"><script>x', "q": '"><script>x', "shelf": '"><script>x'}).text


def test_searching_kinds_and_older_ones(app, client):
    login(client)
    sessions, user = app.state.session_factory, me(app)
    assert "No alerts yet" in client.get("/alerts/sent").text
    for n in range(35):
        sent_alerts.keep(sessions, user, "watchlist", f"Hit number {n:02d}", "100% wool", now=NOW - timedelta(minutes=n))
    sent_alerts.keep(sessions, user, "raffle", "Duskblood", "a raffle", [("Open shop page", "javascript:alert(1)")])
    page = client.get("/alerts/sent").text
    assert page.count("<article") == 30 and page.index("Duskblood") < page.index("Hit number 00") < page.index("Hit number 28") and "Hit number 29" not in page and "javascript:" not in page
    older = re.search(r'href="([^"]+)" class="btn w-full" data-older', page)[1].replace("&amp;", "&")
    page = client.get(older).text
    assert page.count("<article") == 6 and "Hit number 29" in page and "Hit number 34" in page and "data-older" not in page
    assert client.get("/alerts/sent?shelf=release").text.count("<article") == 1
    assert client.get("/alerts/sent?q=number+hit+07").text.count("<article") == 1 and "No alert fits that" in client.get("/alerts/sent?q=5%25").text
    assert client.get("/alerts/sent?q=00%25").text.count("<article") == 30  # "100% wool": the sign itself, not "anything"
    sent_alerts.keep(sessions, user, "raffle", "New", "", now=NOW + timedelta(days=61))
    assert [a.title for a in kept(app)] == ["New"]


def test_a_check_of_another_product_or_another_time_is_not_shown(app, client, phone):
    login(client)
    watch(app)
    posted(app)
    checked(app, "early", ingested_at=NOW - timedelta(hours=9))
    checked(app, "other", title="LEGO Horizon Adventures 77038 Tallneck")
    with app.state.session_factory() as db:
        user = User(email="bob@example.com", display_name="Bob", password_hash="x")
        db.add(user)
        db.commit()
        bob = user.id
    checked(app, "bobs", owner_user_id=bob)
    assert "data-check" not in client.get("/alerts/sent").text and kept(app)[0].deal_id == ""
    checked(app, "dearer", buy_price_gbp=33.0)
    assert 'href="/reports/dearer"' in client.get("/alerts/sent").text  # looked at a moment after the alert: its own check is still to come
    checked(app, "same")
    assert 'href="/reports/same"' in client.get("/alerts/sent").text and kept(app)[0].deal_id == ""


def _paired(app, alert, deal, **more):
    """Whether an alert about one product is given the check of the other."""
    number = sent_alerts.keep(app.state.session_factory, me(app), "watchlist", "Hit", "", about=sent_alerts.About(title=alert[0], url=alert[1], price=50.0))
    checked(app, title=deal[0], buy_url=deal[1], **more)
    with app.state.session_factory() as db:
        return bool(sent_alerts.checks(db, me(app), [db.get(SentAlert, number)]))


CARDS, WEBSPHERE = "https://cards.example.co.uk/products/pokemon-destined-rivals?variant=", "https://toys.example.co.uk/webapp/ProductDisplay?productId="


@pytest.mark.parametrize("alert,deal,more", [
    (("Pokemon Destined Rivals Elite Trainer Box", CARDS + "111"), ("Pokemon Destined Rivals Booster Bundle", CARDS + "222"), {}),
    ((ALOY, WEBSPHERE + "11"), ("LEGO Star Wars Millennium Falcon 75192", WEBSPHERE + "22"), {}),
    ((ALOY, "https://www.lego.com/en-gb/categories/sales-and-deals"), ("LEGO Star Wars Millennium Falcon 75192", "https://www.lego.com/en-gb/categories/sales-and-deals"), {}),
    (("Pokemon Journey Together Booster Box (36 Packs)", "https://a.example/1"), ("Pokemon Journey Together Booster Box (18 Packs)", "https://b.example/2"), {}),
    (("Xenoblade Chronicles X Definitive Edition Switch", "https://a.example/1"), ("Xenoblade Chronicles Definitive Edition Switch", "https://b.example/2"), {}),
    ((ALOY, SHOP), ("LEGO Horizon Adventures 77037 Aloy + 77038 Tallneck", "https://b.example/2"), {}),
    ((ALOY, SHOP), (ALOY + " and another", "https://b.example/2"), {"bundle_items_json": '[{"title": "a"}, {"title": "b"}]'}),
])
def test_an_alert_never_gets_the_check_of_another_product(app, alert, deal, more):
    assert not _paired(app, alert, deal, **more)


@pytest.mark.parametrize("alert,deal", [
    ((ALOY, SHOP), ("LEGO 77037 Aloy & Varl vs Shell-Walker & Sawtooth", "https://b.example/2")),
    (("Pokemon Destined Rivals Elite Trainer Box", CARDS + "111"), ("Pokemon Destined Rivals Elite Trainer Box", CARDS + "111")),
    (("Pokemon Destined Rivals Elite Trainer Box", CARDS + "111"), ("Pokémon TCG: Destined Rivals Elite Trainer Box", "https://b.example/2")),
])
def test_an_alert_gets_the_check_of_its_product_from_any_shop(app, alert, deal):
    assert _paired(app, alert, deal)


def test_what_was_found_is_kept_once_the_day_is_over(app, monkeypatch):
    for n, title in enumerate((ALOY, "LEGO Icons 10316 Rivendell")):
        sent_alerts.keep(app.state.session_factory, me(app), "watchlist", title, "", now=NOW - timedelta(days=2, minutes=n), about=sent_alerts.About(title=title, url="", price=23.99))
    checked(app, ingested_at=NOW - timedelta(days=2))
    for _ in range(2):
        with app.state.session_factory() as db:
            found = sent_alerts.checks(db, me(app), sent_alerts.listed(db, me(app))[0])
        assert {n: d.id for n, d in found.items()} == {1: "aloy"} and [a.deal_id for a in kept(app)] == ["aloy", "-"]
        monkeypatch.setattr(sent_alerts.one_card, "same_product", lambda *a: 1 / 0)  # not asked again


def test_the_last_hits_from_before_the_update_are_on_it(app, client):
    login(client)
    watch(app, hits=1, last_hit_title=ALOY, last_hit_price_gbp=23.99, last_hit_url=SHOP, last_hit_shop="LEGO", last_hit_at=NOW - timedelta(hours=1))
    watch(app, term="LEGO 10316", product_key="lego:10316", last_hit_title="Added from a deal", last_hit_at=NOW)  # never alerted on
    watch(app, term="old", product_key="", source="", hits=3, last_hit_title="Long ago", last_hit_at=NOW - timedelta(days=90))
    assert sent_alerts.first_fill(app.state.session_factory) == 1 and sent_alerts.first_fill(app.state.session_factory) == 0
    checked(app)
    page = client.get("/alerts/sent?q=sawtooth").text
    assert page.count("<article") == 1 and "LONG-TERM HOLD" in page and f'href="{SHOP}"' in page and "a loss of £6.07" in page and "1h ago" in page


def test_the_way_to_it_is_on_every_page(app, client, anon_client):
    page = login(client).get("/").text
    assert page.count('href="/alerts/sent"') >= 3 and "Past alerts" in page  # the bell, "More" and the guide
    assert 'href="/alerts/sent"' in client.get("/alerts").text and 'href="/alerts"' in client.get("/alerts/sent").text
    assert "/alerts/sent?shelf=watchlist" in client.get("/watchlist").text
    assert "hidden lg:inline-flex" in re.search(r'<a href="/alerts/sent" title="Past alerts"[^>]*>', anon_client.get("/").text)[0]


def test_a_search_on_the_feed_says_where_the_hidden_deals_are(app, client):
    checked(app)
    login(client)
    page = client.get("/?q=Aloy+Sawtooth").text
    assert "/reports/aloy" not in page
    link = re.search(r'id="feedHidden"\s+class.*?href="([^"]+)"', page)[1].replace("&amp;", "&")
    assert 'href="/alerts/sent?q=Aloy%20Sawtooth"' in page
    assert "filter=disqualified" in link and "q=Aloy" in link and 'id="deal-aloy"' in client.get(link).text
    assert re.search(r'id="feedHidden" hidden', client.get("/").text)
    assert 'id="deal-aloy"' in client.get("/", params={"filter": "disqualified", "q": "Aloy & Varl vs. Shell-Walker & Sawtooth"}).text  # as it stands in the alert
    assert 'id="deal-aloy"' not in client.get("/?filter=disqualified&q=Aloy+Tallneck").text and 'id="feedHidden"' not in client.get("/?hide_dq=0").text

"""The last look at the market before an alert, and the 10-second target (user, 21 Dec)."""

import asyncio
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models import Deal
from app.schemas import SoldCompItem
from app.services import ebay_uk, worker
from app.services.alert_speed import seconds_left
from app.services.compsapi import CompsApi, is_accessory
from app.services.market_check import MarketCheck, live_on_ebay, sold_on_vinted
from app.services.notifier import build_deal_alert
from app.services.payouts import EBAY_PRIVATE, VINTED, compute_payout_matrix
from app.services.same_item import search_words
from tests.test_fast_price import _comp, _lead, _run

TITLE = "Pokemon Prismatic Evolutions Elite Trainer Box"


def _live(price, title=TITLE + " Sealed", ship=3.0, where="United Kingdom", currency="GBP"):
    return {"title": title, "price": price, "shipping": ship, "location": where, "currency": currency,
            "condition": "Brand New", "url": "https://www.ebay.co.uk/itm/123456789"}


def _sold(price, title="Prismatic Evolutions Elite Trainer Box", condition="new_with_tags", currency="GBP"):
    return {"title": title, "native_price": price, "native_currency": currency, "condition": condition,
            "last_sold": "2026-12-19T10:00:00Z", "url": "https://www.vinted.co.uk/items/1"}


LIVE = [_live(110), _live(115), _live(120, ship=0.0), _live(70, title=TITLE + " Outer Sleeve"), _live(80, where="United States"),
        _live(85, currency="USD"), _live(100, ship=None), _live(109, title=TITLE + " slight ding to corner")]
VINTED_SALES = [_sold(80), _sold(85), _sold(90), _sold(40, condition="very_good"), _sold(230, title=TITLE + " X2"),
                _sold(95, currency="EUR")]


def test_only_real_uk_competition_counts():
    assert live_on_ebay(TITLE, LIVE) == (3, 113.0) and live_on_ebay(TITLE, []) == (0, None)


def test_vinted_needs_three_new_matching_sales():
    assert sold_on_vinted(TITLE, VINTED_SALES) == (3, 85.0)
    assert sold_on_vinted(TITLE, VINTED_SALES[:2]) == (2, None)


def test_vinted_route_uses_its_own_price():
    plain, real = compute_payout_matrix(50, 120), compute_payout_matrix(50, 120, vinted_price_gbp=85)
    row = lambda m, p: next(r for r in m.rows if r.platform == p)  # noqa: E731
    assert row(real, VINTED).sale_price_gbp == 85 and row(real, VINTED).net_profit_gbp < row(plain, VINTED).net_profit_gbp
    assert row(real, EBAY_PRIVATE) .net_profit_gbp == row(plain, EBAY_PRIVATE).net_profit_gbp


def test_only_clear_accessory_labels_are_dropped():
    assert is_accessory({"ai": {"kind": "accessory", "junk": True, "confidence": 0.98}})
    assert not is_accessory({"ai": {"kind": "lot", "junk": True, "confidence": 0.99}})  # it calls single bundles lots
    assert not is_accessory({"ai": {"kind": "parts", "confidence": 0.5}}) and not is_accessory({"title": "x"})


@pytest.mark.parametrize("title,words", [
    ("LEGO Marvel Super Heroes 76178 Daily Bugle Set", "lego 76178"),
    ("Pokemon TCG Scarlet & Violet Destined Rivals Elite Trainer Box (standard, sealed)", "destined rivals elite trainer box"),
])
def test_search_words(title, words):
    assert search_words(title) == words


def _setup(app, test_settings, tmp_path, delay=0.0, posted_ago=1.0):
    async def handler(request):
        await asyncio.sleep(delay)
        return httpx.Response(200, json={"items": LIVE if request.url.path == "/v1/active" else VINTED_SALES},
                              headers={"X-Quota-Monthly": "5000", "X-Quota-Used": "20"})

    settings = test_settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "v.txt")})
    api = CompsApi(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    api._save({**api._load(), "quota": 5000})
    with app.state.session_factory() as db:
        db.add(Deal(id="m1", title=TITLE, retailer="Argos", buy_url="https://shop.example/p", buy_price_gbp=50.0,
                    avg_sold_price_gbp=120.0, fee_amount_gbp=15.6, net_profit_gbp=49.9, net_roi_pct=99.8, qualified=True,
                    guild_name="G", channel_name="c", channel_id="1", raw_text="x",
                    posted_at=datetime.now(timezone.utc) - timedelta(seconds=posted_ago)))
        db.commit()
        deal = db.get(Deal, "m1")
        _ = deal.comps
        db.expunge(deal)
    return deal, MarketCheck(api, app.state.settings, app.state.session_factory)


def _dispatch(app, monkeypatch, deal, market):
    sent = []

    async def fake_send(deal, settings, **kw):
        sent.append(build_deal_alert(deal, "http://x"))
        return {"ntfy": True}

    monkeypatch.setattr(worker, "send_deal_notifications", fake_send)
    started = time.monotonic()
    assert asyncio.run(worker.dispatch_user_notifications(deal, app.state.settings, app.state.session_factory, market=market))
    return sent, time.monotonic() - started


def test_the_alert_shows_the_market(app, client, monkeypatch, test_settings, tmp_path):
    deal, market = _setup(app, test_settings, tmp_path)
    sent, _ = _dispatch(app, monkeypatch, deal, market)
    text = " ".join(sent[0].lines)
    assert "3 for sale, cheapest £113.00" in text and "matching it" in text
    with app.state.session_factory() as db:
        assert db.get(Deal, "m1").vinted_price_gbp == 85
    page = client.get("/reports/m1").text
    assert "cheapest £113.00" in page and "sells for about £85.00" in page


def test_a_slow_market_check_never_holds_the_alert(app, monkeypatch, test_settings, tmp_path):
    deal, market = _setup(app, test_settings, tmp_path, delay=5.0, posted_ago=7.0)  # 1.5 s left
    sent, took = _dispatch(app, monkeypatch, deal, market)
    assert sent and took < 3 and market.stats["too_slow"] == 1


def test_out_of_time_alerts_first_and_checks_after(app, monkeypatch, test_settings, tmp_path):
    deal, market = _setup(app, test_settings, tmp_path, posted_ago=9.0)
    sent, _ = _dispatch(app, monkeypatch, deal, market)
    assert "for sale" not in " ".join(sent[0].lines) and market.stats["checked"] == 1


def test_seconds_left():
    now = datetime.now(timezone.utc)
    assert seconds_left(Deal(posted_at=now - timedelta(seconds=3)), now) == pytest.approx(5.5)
    assert seconds_left(Deal(posted_at=now - timedelta(minutes=30)), now) == 4.0


def test_paid_plan_skips_the_slow_home_route(monkeypatch):
    class Paid:
        enabled = paid_plan = True
        left_today = staticmethod(lambda: 50)

        async def sold_comps(self, query):
            return [SoldCompItem(price_gbp=10, title="x", url="https://www.ebay.co.uk/itm/123456789")]

    async def home(*a, **k):
        raise AssertionError("home route used")

    monkeypatch.setattr(ebay_uk, "_fetch_sold_direct", home)
    monkeypatch.setattr(ebay_uk, "COMPSAPI", Paid())
    comps, ok = asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("paid plan first", paid_fallback=True))
    assert ok and len(comps) == 1


def test_fast_only_posts_use_no_ai_and_cannot_loop(app, monkeypatch):
    class Screener:
        got = []

        def submit(self, lead):
            self.got.append(lead.fast_only)
            return True

    app.state.worker_pool.free_screener = Screener()
    lead = _lead()
    lead.fast_only = True
    deal, ai, _, _ = _run(app, monkeypatch, [_comp(100)], lead=lead)
    assert deal is None and ai == 0 and Screener.got == [False]
    lead = _lead()
    lead.fast_only = True
    deal, ai, _, _ = _run(app, monkeypatch, [_comp(p, n=i) for i, p in enumerate((100, 105, 110))], lead=lead)
    assert deal.qualified and ai == 0

"""Gem scanner (verified, profitable, unsaturated shared deals) and the raffle scanner (no sold prices, ever)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.models import Deal, Raffle, User
from app.schemas import IngestPayload
from app.services.ai_budget import AIBudgetExceeded
from app.services.gems import is_gem
from app.services.raffles import (
    LONDON,
    RaffleScanner,
    is_raffle_post,
    parse_closes_at,
    raffle_alert_text,
    raffle_lead,
    users_to_alert,
)
from app.services.research import SATURATION_HIGH
from app.services.worker import should_notify_deal

# ------------------------------------------------------------------------------------------------------- gems


def _deal(deal_id="d1", **kw) -> Deal:
    base = dict(
        id=deal_id, guild_name="UK Cooks", channel_name="lego-deals", channel_id="1", raw_text="LEGO 10311",
        title="LEGO Orchid 10311", retailer="Argos", buy_url="https://www.argos.co.uk/p/1", buy_price_gbp=20.0,
        avg_sold_price_gbp=70.0, fee_pct_used=13.0, fee_amount_gbp=9.1, shipping_gbp=3.0, net_profit_gbp=37.9,
        net_roi_pct=189.5, qualified=True, price_basis="verified", saturation_label="",
    )
    base.update(kw)
    return Deal(**base)


def test_gem_rules():
    assert is_gem(_deal())
    assert not is_gem(_deal(price_basis="ai_estimate"))
    assert not is_gem(_deal(qualified=False))
    assert not is_gem(_deal(saturation_label=SATURATION_HIGH))
    assert not is_gem(_deal(owner_user_id=1))  # private scans are never gems


def test_gems_tab_lists_only_gems(app):
    with app.state.session_factory() as db:
        db.add(_deal("gem-1", title="Gem Orchid", is_gem=True))
        db.add(_deal("plain-1", title="Plain Bundle", is_gem=False, price_basis="ai_estimate"))
        db.commit()
    page = TestClient(app).get("/?filter=gems")
    assert page.status_code == 200
    assert "Gem Orchid" in page.text and "Plain Bundle" not in page.text
    assert "data-gem" in page.text


def test_gem_alert_beats_the_category_toggle():
    deal = _deal(is_gem=True, net_profit_gbp=40.0)
    rt = SimpleNamespace(min_net_profit_gbp=30.0)
    ok, why = should_notify_deal(deal, rt)
    assert ok and "Gem" in why


# ---------------------------------------------------------------------------------------------- detection


@pytest.mark.parametrize(
    "text,urls,expected",
    [
        ("Pokemon 151 UPC raffle now live at Smyths, retail £119.99", [], True),
        ("LEGO UCS Falcon ballot open – enter here", ["https://www.lego.com/en-gb/raffle"], True),
        ("Launch draw for the new limited edition console, entries close Friday", [], True),
        ("Server giveaway! React to enter, invite 3 friends", [], False),
        ("Who's going to the pub tonight", [], False),
        ("Great price on Orchid £24.99", ["https://www.argos.co.uk/p/1"], False),
    ],
)
def test_is_raffle_post(text, urls, expected):
    assert is_raffle_post(text, urls) is expected


def _payload(content: str, channel="raffles-uk") -> IngestPayload:
    return IngestPayload(channel_id="9", channel_name=channel, content=content)


def test_shoe_raffles_are_excluded():
    assert raffle_lead(_payload("Nike Dunk Low raffle live, retail £100, sizes UK 6-12 https://www.size.co.uk/r")) is None
    lead = raffle_lead(_payload("Pokemon Prismatic ETB raffle live at Smyths retail £54.99 https://www.smyths.co.uk/r"))
    assert lead is not None and lead.kind == "raffle"


def test_parse_closes_at():
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)  # Sunday, GMT
    assert parse_closes_at("Entries close 18:00", now) == datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)
    assert parse_closes_at("closes 9am", now) == datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)  # already past
    assert parse_closes_at("ends tomorrow 6pm", now) == datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
    assert parse_closes_at("entries close 15/12 23:59", now) == datetime(2026, 12, 15, 23, 59, tzinfo=timezone.utc)
    assert parse_closes_at("closes 3 Jan 10am", now) == datetime(2027, 1, 3, 10, 0, tzinfo=timezone.utc)
    assert parse_closes_at("closing Friday 10am", now).astimezone(LONDON).weekday() == 4
    summer = datetime(2027, 7, 1, 9, 0, tzinfo=timezone.utc)
    assert parse_closes_at("closes 18:00", summer) == datetime(2027, 7, 1, 17, 0, tzinfo=timezone.utc)  # BST
    assert parse_closes_at("raffle live now", now) is None


# ---------------------------------------------------------------------------------------------- valuation


class FakeEngine:
    def __init__(self, *, search_ok=True, raise_budget=False, resale=(160.0, 210.0)):
        self.search_ok, self.raise_budget, self.resale = search_ok, raise_budget, resale
        self.extract_calls = 0
        self.grounded_calls: list[str] = []

    def can_search(self) -> bool:
        return self.search_ok

    async def _call_model(self, *, model, contents, use_search=False):
        self.extract_calls += 1
        return SimpleNamespace(text=json.dumps({
            "is_raffle": True, "title": "Pokemon 151 Ultra Premium Collection", "retailer": "Smyths",
            "retail_price_gbp": 119.99, "entry_url": "https://www.smyths.co.uk/raffle/151",
            "closes": "", "release_date": "20 Dec", "search_query": "pokemon 151 upc",
        }))

    async def _generate_grounded(self, *, model, prompt, use_search):
        if self.raise_budget:
            raise AIBudgetExceeded("search share used")
        self.grounded_calls.append(model)
        low, high = self.resale
        return (
            json.dumps({"est_resale_low_gbp": low, "est_resale_high_gbp": high, "hype": "high", "reasons": [
                "Demand: sold out in minutes in Japan.", "Price: pre-orders asking £200+.", "Risk: a reprint is possible."]}),
            [{"title": "Pre-order asks", "url": "https://example.com/asks"}],
        )


@pytest.fixture()
def no_sold_prices(monkeypatch):
    """Raffles are first releases: any sold-price lookup is a bug."""

    async def _forbidden(*a, **k):
        raise AssertionError("raffle valuation must never look up sold prices")

    for target in (
        "app.services.ebay_uk.fetch_ebay_uk_sold_comps",
        "app.services.research.fetch_ebay_uk_sold_comps",
        "app.services.free_screen.fetch_ebay_uk_sold_comps_checked",
    ):
        monkeypatch.setattr(target, _forbidden)

    async def _asks(query, **k):
        return 7, [180.0, 200.0, 220.0]

    monkeypatch.setattr("app.services.raffles.fetch_ebay_uk_active_asks", _asks)


def _lead(content="Pokemon 151 UPC raffle live at Smyths, retail £119.99, entries close 23:59 https://www.smyths.co.uk/raffle/151"):
    return raffle_lead(_payload(content))


def test_raffle_valued_from_hype_and_asks_not_sales(app, test_settings, no_sold_prices):
    engine = FakeEngine()
    scanner = RaffleScanner(test_settings, app.state.session_factory, engine)
    raffle = asyncio.run(scanner.process(_lead()))
    assert raffle is not None and raffle.valuation_state == "valued"
    assert engine.grounded_calls == [test_settings.gemini_research_model]  # exactly one grounded call
    assert raffle.ask_count == 7 and raffle.ask_median_gbp == 200.0
    assert raffle.hype == "high" and raffle.est_resale_low_gbp == 160.0
    # Profit from the LOW end: 160 - 13% fee - postage - retail
    rt_ship = 6.5  # an Ultra Premium Collection goes as a medium parcel
    assert raffle.est_profit_gbp == pytest.approx(160 - 160 * 0.13 - rt_ship - 119.99, abs=0.01)
    assert raffle.closes_at is not None


def test_raffle_valuation_deferred_when_search_paused(app, test_settings, no_sold_prices):
    for engine in (FakeEngine(search_ok=False), FakeEngine(raise_budget=True)):
        scanner = RaffleScanner(test_settings, app.state.session_factory, engine)
        raffle = asyncio.run(scanner.process(_lead()))
        assert raffle.valuation_state == "pending" and raffle.est_profit_gbp is None
        assert engine.grounded_calls == []


def test_pending_raffles_revalued_once_allowance_returns(app, test_settings, no_sold_prices):
    paused = FakeEngine(search_ok=False)
    scanner = RaffleScanner(test_settings, app.state.session_factory, paused)
    asyncio.run(scanner.process(_lead()))
    paused.search_ok = True
    assert asyncio.run(scanner.revalue_pending()) == 1
    assert len(paused.grounded_calls) == 1
    assert asyncio.run(scanner.revalue_pending()) == 0  # never re-researched
    assert len(paused.grounded_calls) == 1


def test_raffle_alert_threshold(app, test_settings, no_sold_prices):
    sent = []

    async def notify(raffle):
        sent.append(raffle_alert_text(raffle)[0])
        return True

    big = RaffleScanner(test_settings, app.state.session_factory, FakeEngine(resale=(260.0, 300.0)), notify=notify)
    raffle = asyncio.run(big.process(_lead()))
    assert sent and sent[0].startswith("🎟️ Raffle — Enter:") and "profit" in sent[0]
    assert raffle.recommendation == "enter"
    why = raffle.verdict_note.split("\n")
    assert why[0].startswith("Profit if won: about £") and "bar" in why[0]
    assert any(line.startswith("Demand:") for line in why) and any(line.startswith("Risk:") for line in why)
    body = raffle_alert_text(raffle)[1]
    assert "Why: Demand:" in body
    with app.state.session_factory() as db:
        assert db.get(Raffle, raffle.id).notified_at is not None
        assert users_to_alert(db, test_settings, raffle)  # admin's £15 test bar is cleared

        small = Raffle(title="Meh", est_profit_gbp=5.0)
        assert users_to_alert(db, test_settings, small) == []


def test_close_finished(app, test_settings):
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        db.add(Raffle(id="past", title="Past", closes_at=now - timedelta(minutes=1)))
        db.add(Raffle(id="old", title="Old", created_at=now - timedelta(days=8)))
        db.add(Raffle(id="live", title="Live", closes_at=now + timedelta(hours=3)))
        db.commit()
    assert RaffleScanner(test_settings, app.state.session_factory, FakeEngine()).close_finished() == 2


# ------------------------------------------------------------------------------------------- ingest + UI


def test_ingest_routes_raffle_posts(app, test_settings):
    queued = []
    app.state.worker_pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    http = TestClient(app)
    h = {"X-API-Key": test_settings.ingest_secret}
    body = {"channel_id": "9", "channel_name": "raffles-uk",
            "content": "LEGO UCS Falcon raffle live at LEGO, retail £734.99, enter here https://www.lego.com/en-gb/r/1"}
    first = http.post("/api/ingest", json=body, headers=h).json()
    assert first["status"] == "queued" and first["reason"] == "raffle"
    assert queued and queued[0].kind == "raffle"
    again = http.post("/api/ingest", json=body, headers=h).json()
    assert again.get("reason") == "duplicate_24h"
    shoes = dict(body, channel_name="sneaker-raffles", content="Nike Dunk raffle live retail £100 https://www.nike.com/gb/r")
    assert http.post("/api/ingest", json=shoes, headers=h).json().get("reason") != "raffle"
    assert len(queued) == 1


def test_raffles_page_renders_for_guests(app):
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        db.add(Raffle(id="r1", title="Valued Raffle Item", retailer="Smyths", valuation_state="valued",
                      retail_price_gbp=100.0, est_resale_low_gbp=180.0, est_resale_high_gbp=220.0, est_profit_gbp=52.0,
                      hype="high", entry_url="https://www.smyths.co.uk/r", closes_at=now + timedelta(hours=2),
                      sources_json=json.dumps([{"title": "x", "url": "javascript:alert(1)"}])))
        db.add(Raffle(id="r2", title="Pending Raffle Item", entry_url="javascript:alert(1)"))
        db.add(Raffle(id="r3", title="Closed Raffle Item", status="closed"))
        db.commit()
    page = TestClient(app).get("/raffles")
    assert page.status_code == 200
    text = page.text
    assert "Valued Raffle Item" in text and "Pending Raffle Item" in text and "Closed Raffle Item" not in text
    assert text.index("Valued Raffle Item") < text.index("Pending Raffle Item")
    assert "no sales exist yet" in text and "Valued later" in text and "High hype" in text
    assert "javascript:" not in text
    assert 'href="/raffles"' in text


def test_health_reports_raffles(client):
    data = client.get("/health").json()
    assert "raffles" in data and "open" in data["raffles"]


def test_verdict_from_the_numbers():
    from app.services.raffles import apply_verdict

    def verdict(profit, hype="high", reasons=None):
        r = Raffle(title="x", est_profit_gbp=profit, hype=hype)
        apply_verdict(r, {"reasons": reasons or ["Demand: d", "Price: p", "Risk: r"]}, 30.0)
        return r.recommendation, r.verdict_note.split("\n")

    assert verdict(45)[0] == "enter"
    assert verdict(45, hype="low")[0] == "maybe"  # numbers good, buzz weak
    rec, lines = verdict(12)
    assert rec == "maybe" and "under your £30 bar" in lines[0]
    rec, lines = verdict(-8)
    assert rec == "skip" and lines[0].startswith("Likely loss")
    assert verdict(None)[0] == "maybe"
    assert len(verdict(45, reasons=["a", "b", "c", "d", "e"])[1]) == 4  # money line + 3 reasons


def test_page_shows_verdict_and_why(app):
    with app.state.session_factory() as db:
        db.add(Raffle(id="v1", title="Why Raffle", valuation_state="valued", est_profit_gbp=50.0, recommendation="enter",
                      verdict_note="Profit if won: about £50 after fees and postage, above your £30 bar.\nDemand: huge."))
        db.commit()
    page = TestClient(app).get("/raffles").text
    assert 'data-recommendation="enter"' in page and "✅ Enter" in page
    assert "data-why" in page and "<li>Demand: huge.</li>" in page

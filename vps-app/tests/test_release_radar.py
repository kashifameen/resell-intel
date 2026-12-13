"""Release Radar: upcoming hype releases from the wider internet (one budgeted grounded search, no sold prices)."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.models import Raffle
from app.services.ai_budget import AIBudgetExceeded
from app.services.raffles import RaffleScanner, raffle_alert_text, users_to_alert
from app.services.release_radar import ReleaseRadar
from tests.conftest import login, register_user


def _future(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


class FakeEngine:
    def __init__(self, *, search_ok=True, fail=None, releases=None):
        self.search_ok, self.fail = search_ok, fail
        self.calls: list[str] = []
        self.releases = releases if releases is not None else [
            {"title": "Pokemon Flowing Fists Pokemon Center ETB", "product_type": "ETB", "game": "Pokemon",
             "release_date": _future(50), "retailer": "Pokemon Center UK", "buy_url": "https://www.pokemoncenter.com/en-gb",
             "rrp_gbp": 54.99, "est_resale_low_gbp": 110.0, "est_resale_high_gbp": 140.0, "hype": "high",
             "preorders_open": "2027-01-08", "reasons": ["Demand: PC exclusives sold out in 5 days last set.",
             "Price: Japanese promo sells for $300.", "Risk: wider allocation this time."]},
            {"title": "Lorcana Into the Inkdark Booster Box", "product_type": "booster box", "game": "Lorcana",
             "release_date": _future(60), "retailer": "Zatu", "buy_url": "javascript:alert(1)", "rrp_gbp": 120.0,
             "est_resale_low_gbp": 125.0, "est_resale_high_gbp": 150.0, "hype": "medium", "preorders_open": "open now", "why": "Collector boosters."},
            {"title": "Already Out Set", "release_date": _future(-3), "rrp_gbp": 10, "est_resale_low_gbp": 90},
            {"title": "", "release_date": _future(10)},
            "junk",
        ]

    def can_search(self):
        return self.search_ok

    async def _generate_grounded(self, *, model, prompt, use_search):
        if self.fail:
            raise self.fail
        assert use_search and "NO sold prices" in prompt and "pre-orders open" in prompt
        self.calls.append(model)
        return json.dumps({"releases": self.releases}), [{"title": "PokeBeach", "url": "https://www.pokebeach.com/x"}]


@pytest.fixture()
def no_sold_prices(monkeypatch):
    async def _forbidden(*a, **k):
        raise AssertionError("unreleased products have no sold prices: never look them up")

    for target in ("app.services.ebay_uk.fetch_ebay_uk_sold_comps", "app.services.research.fetch_ebay_uk_sold_comps"):
        monkeypatch.setattr(target, _forbidden)

    async def _asks(query, **k):
        return 4, [120.0, 130.0]

    monkeypatch.setattr("app.services.release_radar.fetch_ebay_uk_active_asks", _asks)


def _radar(app, settings, engine, notify=None):
    scanner = RaffleScanner(settings, app.state.session_factory, engine, notify=notify)
    return ReleaseRadar(settings, app.state.session_factory, engine, scanner)


def test_one_search_stores_upcoming_items_and_dedups(app, test_settings, no_sold_prices):
    engine = FakeEngine()
    radar = _radar(app, test_settings, engine)
    run = asyncio.run(radar.run())
    assert run.status == "ok" and run.items == 2
    assert engine.calls == [test_settings.gemini_research_model]
    with app.state.session_factory() as db:
        rows = db.query(Raffle).filter(Raffle.source == "radar").order_by(Raffle.title).all()
        assert [r.title for r in rows] == ["Lorcana Into the Inkdark Booster Box", "Pokemon Flowing Fists Pokemon Center ETB"]
        etb = rows[1]
        assert etb.est_profit_gbp == pytest.approx(110 - 110 * 0.13 - 4.5 - 54.99, abs=0.01)
        assert etb.ask_count == 4 and etb.ask_median_gbp == 125.0
        assert etb.entry_url.startswith("https://") and rows[0].entry_url == ""  # javascript: dropped
        assert etb.raw_text == "ETB · pre-orders open 2027-01-08" and "pre-orders open now" in rows[0].raw_text
        assert etb.recommendation == "enter" and etb.verdict_note.split("\n")[1].startswith("Demand:")
        assert rows[0].recommendation == "skip" and "Collector boosters." in rows[0].verdict_note
    asyncio.run(radar.run())  # a second sweep updates, never duplicates
    with app.state.session_factory() as db:
        assert db.query(Raffle).filter(Raffle.source == "radar").count() == 2


def test_deferred_when_search_paused_and_schedule(app, test_settings, no_sold_prices):
    for engine in (FakeEngine(search_ok=False), FakeEngine(fail=AIBudgetExceeded("paused"))):
        radar = _radar(app, test_settings, engine)
        assert asyncio.run(radar.run()).status == "deferred"
        assert radar.due()  # deferred runs retry
    ok = _radar(app, test_settings, FakeEngine())
    asyncio.run(ok.run())
    assert not ok.due()
    assert ok.due(datetime.now(timezone.utc) + timedelta(hours=169))
    failing = _radar(app, test_settings, FakeEngine(fail=RuntimeError("402 credit")))
    assert asyncio.run(failing.run()).status == "failed"
    soon = datetime.now(timezone.utc) + timedelta(days=8)  # weekly run is due, but the last attempt failed...
    assert not failing.due(datetime.now(timezone.utc) + timedelta(hours=2))  # ...so wait 6 h after an API error
    assert failing.due(soon)


def test_restart_does_not_rerun_within_the_week(app, test_settings, no_sold_prices):
    asyncio.run(_radar(app, test_settings, FakeEngine()).run())
    assert not _radar(app, test_settings, FakeEngine()).due()  # state lives in radar_runs, not memory


def test_alert_only_above_bar(app, test_settings, no_sold_prices):
    sent = []

    async def notify(raffle):
        with app.state.session_factory() as db:
            if users_to_alert(db, test_settings, raffle):  # same per-user bar as the live alert
                sent.append(raffle_alert_text(raffle)[0])
                return True
        return False

    asyncio.run(_radar(app, test_settings, FakeEngine(), notify=notify).run())
    assert len(sent) == 1 and sent[0].startswith("🔭 Upcoming — Buy: Pokemon Flowing Fists")  # Lorcana loses money


def test_page_section_and_admin_button(app, test_settings, no_sold_prices):
    asyncio.run(_radar(app, test_settings, FakeEngine()).run())
    guest = TestClient(app).get("/raffles").text
    assert "Upcoming hype releases" in guest and "Pokemon Flowing Fists" in guest
    assert "not released yet" in guest and "data-radar-run" not in guest
    with TestClient(app) as admin:
        login(admin)
        assert "data-radar-run" not in admin.get("/raffles").text  # Gemini radar off by default (import mode)
        assert admin.post("/raffles/radar/run", follow_redirects=False).headers["location"] == "/raffles?radar=off"
        app.state.release_radar.settings = test_settings.model_copy(update={"radar_enabled": True})
        page = admin.get("/raffles").text
        assert "data-radar-run" in page
        app.state.release_radar.engine = FakeEngine(search_ok=False)
        resp = admin.post("/raffles/radar/run", follow_redirects=False)
        assert resp.status_code == 303 and resp.headers["location"] == "/raffles?radar=deferred"
        assert "postponed" in admin.get("/raffles?radar=deferred").text
    other = register_user(app, "member@example.com")
    resp = other.post("/raffles/radar/run", follow_redirects=False)
    assert resp.headers["location"] == "/raffles"  # non-admins can't spend the budget


def test_health_has_radar_block(client):
    data = client.get("/health").json()["radar"]
    assert {"enabled", "last_run", "upcoming", "next_run"} <= set(data)


def test_weekly_and_cost_aware(app, test_settings, monkeypatch):
    radar = _radar(app, test_settings, FakeEngine())
    assert radar.interval_hours() == 168  # weekly by default ($0.15 a run fits easily)
    monkeypatch.setattr(radar, "_month_budget", lambda: 6.0)
    monkeypatch.setattr(radar, "run_cost_estimate", lambda: 0.40)  # dear runs: 15% of $6 = $0.90 -> ~2 runs
    assert radar.interval_hours() > 300
    monkeypatch.setattr(radar, "_month_budget", lambda: 0.0)  # uncapped
    assert radar.interval_hours() == 168


def test_run_cost_is_measured(app, test_settings, no_sold_prices):
    from app.services.ai_budget import AIBudget

    engine = FakeEngine()
    settings = test_settings.model_copy(update={"ai_monthly_budget_usd": 10.0})
    engine.budget = AIBudget(settings)
    original = engine._generate_grounded

    async def costly(**kw):
        engine.budget._today.cost_usd += 0.12  # what a real grounded call would record
        return await original(**kw)

    engine._generate_grounded = costly
    run = asyncio.run(_radar(app, settings, engine).run())
    assert run.cost_usd == pytest.approx(0.12)
    assert _radar(app, settings, engine).run_cost_estimate() == pytest.approx(0.12)


def _import_payload():
    closes = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0).isoformat()
    return {
        "origin": "claude daily research",
        "sources": [{"title": "Release calendar", "url": "https://example.com/cal"}, {"title": "bad", "url": "javascript:x"}],
        "releases": [
            {"title": "Pokemon Flowing Fists Pokemon Center ETB", "product_type": "ETB", "game": "Pokemon",
             "release_date": _future(50), "retailer": "Pokemon Center UK", "buy_url": "https://www.pokemoncenter.com/en-gb",
             "preorders_open": "open now", "rrp_gbp": 54.99, "est_resale_low_gbp": 110, "est_resale_high_gbp": 140,
             "hype": "high", "reasons": ["Demand: sold out in days last set."]},
            {"kind": "raffle", "title": "Pokemon 30th Celebration ETB ballot", "retailer": "Smyths",
             "entry_url": "https://www.smythstoys.com/uk/en-gb/x", "closes_at": closes, "rrp_gbp": 49.99,
             "est_resale_low_gbp": 95, "est_resale_high_gbp": 120, "hype": "high",
             "sources": [{"title": "News", "url": "https://example.com/news"}]},
            {"kind": "raffle", "title": "Closed ballot", "closes_at": "2020-01-01T10:00:00Z", "est_resale_low_gbp": 50},
            {"title": "Past set", "release_date": _future(-2)},
            "junk",
        ],
    }


def test_import_needs_ingest_key(client):
    assert client.post("/api/radar/import", json=_import_payload()).status_code == 401
    assert client.post("/api/radar/import", json=_import_payload(), headers={"X-API-Key": "wrong"}).status_code == 401


def test_import_stores_releases_and_web_raffles_without_ai(app, test_settings, no_sold_prices):
    app.state.release_radar.engine = FakeEngine(fail=AssertionError("imports must not call Gemini"))
    headers = {"X-API-Key": test_settings.ingest_secret}
    with TestClient(app) as c:
        resp = c.post("/api/radar/import", json=_import_payload(), headers=headers)
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert (body["releases"], body["raffles"], body["skipped"]) == (1, 1, 3)
        c.post("/api/radar/import", json=_import_payload(), headers=headers)  # daily re-run updates, never duplicates
        page = c.get("/raffles").text
    with app.state.session_factory() as db:
        rows = {r.source: r for r in db.query(Raffle).all()}
        assert db.query(Raffle).count() == 2
        etb, ballot = rows["radar"], rows["web"]
        assert etb.recommendation == "enter" and etb.ask_count == 4 and "pre-orders open now" in etb.raw_text
        assert [s["url"] for s in etb.sources] == ["https://example.com/cal"]  # unsafe link dropped
        assert ballot.retailer == "Smyths" and ballot.recommendation == "enter"
        assert ballot.sources[0]["url"] == "https://example.com/news"
    assert "Pokemon 30th Celebration ETB ballot" in page and "found on the web" in page
    status = app.state.release_radar.status()
    assert status["last_status"] == "imported" and status["mode"] == "import" and status["upcoming"] == 1


def test_github_issue_feed_imports_on_change_only(app, test_settings, no_sold_prices, monkeypatch):
    from app.services.release_radar import feed_payload

    radar = app.state.release_radar
    radar.engine = FakeEngine(fail=AssertionError("the feed must not call Gemini"))
    body = "Updated daily.\n\n```json\n" + json.dumps(_import_payload()) + "\n```\n"
    calls = {"n": 0}
    responses = [
        (200, {"updated_at": "2026-12-14T06:45:00Z", "body": body}, '"e1"'),
        (304, None, '"e1"'),
        (200, {"updated_at": "2026-12-14T06:45:00Z", "body": body}, '"e2"'),  # same edit, new etag
        (500, None, ""),
    ]

    async def fake_fetch():
        calls["n"] += 1
        return responses[calls["n"] - 1]

    monkeypatch.setattr(radar, "_fetch_issue", fake_fetch)
    first = asyncio.run(radar.poll_feed())
    assert first and (first["releases"], first["raffles"]) == (1, 1)
    assert asyncio.run(radar.poll_feed()) is None  # 304: unchanged
    assert asyncio.run(radar.poll_feed()) is None  # same updated_at: not re-imported
    assert asyncio.run(radar.poll_feed()) is None and radar.feed["error"] == "GitHub HTTP 500"
    assert radar.status()["feed"]["imported_at"]
    with app.state.session_factory() as db:
        assert db.query(Raffle).count() == 2
    assert feed_payload("no fence") is None and feed_payload("```json\n{bad\n```") is None

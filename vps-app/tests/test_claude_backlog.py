"""Claude backup while Gemini is paused: backlog, public list, valuation feed -> deals."""

from __future__ import annotations

import asyncio
import json

from fastapi.testclient import TestClient

from app.models import BacklogLead, Deal
from app.schemas import NormalizedLead, SoldCompItem
from app.services import free_screen


def _lead(n: int = 1, text: str = "Title: LEGO Icons 10497 Galaxy Explorer\nNow £45.00 at Argos") -> NormalizedLead:
    return NormalizedLead(
        guild_name="G", channel_name="lego-restocks", channel_id="c1", timestamp="2026-12-13T12:00:00+00:00",
        unified_text=text, urls=["https://www.argos.co.uk/product/1"], canonical_url="https://www.argos.co.uk/product/1",
        dedup_hash=f"hash-{n}", item_fingerprint=f"fp-{n}", image_urls=[],
    )


def test_screen_keeps_promising_lead_for_claude_only_while_paused(app, monkeypatch):
    async def comps(query, **kw):
        return [SoldCompItem(price_gbp=p) for p in (110.0, 120.0, 130.0)], True

    monkeypatch.setattr(free_screen, "fetch_ebay_uk_sold_comps_checked", comps)
    screener, backlog = app.state.free_screener, app.state.claude_backlog
    queued = []
    monkeypatch.setattr(screener.worker_pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)

    backlog.ai_paused = lambda: False
    assert asyncio.run(screener.screen(_lead(1))) and len(queued) == 1  # Gemini available: normal AI queue

    backlog.ai_paused = lambda: True
    assert asyncio.run(screener.screen(_lead(2))) and len(queued) == 1  # paused: kept for Claude instead
    assert not asyncio.run(screener.screen(_lead(2)))  # same post twice is not stored twice
    with app.state.session_factory() as db:
        row = db.query(BacklogLead).one()
        assert row.status == "pending" and row.buy_price_gbp == 45.0 and row.est_profit_gbp > 50

    body = TestClient(app).get("/api/backlog").json()
    assert body["ai_paused"] is True and body["pending_count"] == 1
    assert body["pending"][0]["search_query"].startswith("LEGO Icons 10497")
    assert "ingest" not in json.dumps(body).lower()


def test_backlog_full_keeps_the_best_leads(app, test_settings):
    backlog = app.state.claude_backlog
    backlog.settings.backlog_max_pending = 2
    assert backlog.offer(_lead(1), buy_price=10, query="aaaaaa", est_profit=20)
    assert backlog.offer(_lead(2), buy_price=10, query="bbbbbb", est_profit=40)
    assert not backlog.offer(_lead(3), buy_price=10, query="cccccc", est_profit=15)  # weaker than all: dropped
    assert backlog.offer(_lead(4), buy_price=10, query="dddddd", est_profit=60)  # replaces the £20 one
    assert [p["est_profit_gbp"] for p in backlog.pending()] == [60, 40]


def test_valuation_feed_turns_claude_valuations_into_deals(app, monkeypatch):
    backlog = app.state.claude_backlog
    backlog.offer(_lead(1), buy_price=45, query="LEGO 10497 Galaxy Explorer", est_profit=60)
    backlog.offer(_lead(2), buy_price=10, query="random thing", est_profit=30)
    with app.state.session_factory() as db:
        ids = [r.id for r in db.query(BacklogLead).order_by(BacklogLead.id)]
    payload = {"valuations": [
        {
            "id": ids[0], "title": "LEGO Icons 10497 Galaxy Explorer", "brand": "LEGO",
            "avg_sold_price_gbp": 125, "notes": "Out of print, steady demand", "category": "lego",
            "comps": [
                {"price_gbp": 120, "title": "10497 sealed", "url": "https://www.ebay.co.uk/itm/111", "sold_date": "10 Dec"},
                {"price_gbp": 125, "title": "10497", "url": "https://www.ebay.co.uk/itm/222"},
                {"price_gbp": 130, "title": "10497 new", "url": "https://www.ebay.co.uk/itm/333"},
                {"price_gbp": 0, "title": "bad"},
            ],
        },
        {"id": ids[1], "verdict": "skip", "notes": "Not a product"},
        {"id": 99999, "avg_sold_price_gbp": 50},  # unknown id: ignored
    ]}
    body = "Updated.\n\n```json\n" + json.dumps(payload) + "\n```\n"
    responses = [
        (200, {"updated_at": "2026-12-13T18:00:00Z", "body": body}, '"e1"'),
        (200, {"updated_at": "2026-12-13T18:00:00Z", "body": body}, '"e2"'),
    ]

    async def fake_fetch():
        return responses.pop(0)

    sent = []

    async def fake_notify(deal, settings, session_factory, **kw):
        sent.append(deal.id)
        return True

    monkeypatch.setattr(backlog, "_fetch_issue", fake_fetch)
    monkeypatch.setattr("app.services.worker.dispatch_user_notifications", fake_notify)
    result = asyncio.run(backlog.poll_feed())
    assert result == {"deals": 1, "skipped": 1, "ignored": 1}
    assert asyncio.run(backlog.poll_feed()) is None  # same edit: not imported twice
    with app.state.session_factory() as db:
        deal = db.query(Deal).one()
        assert deal.avg_sold_price_gbp == 125 and deal.buy_price_gbp == 45
        assert deal.net_profit_gbp > 50 and len(deal.comps) == 3 and "Claude" in deal.model_used
        rows = {r.id: r for r in db.query(BacklogLead)}
        assert rows[ids[0]].status == "valued" and rows[ids[0]].deal_id == deal.id
        assert rows[ids[1]].status == "skipped"
    assert sent == [deal.id]
    status = TestClient(app).get("/health").json()["backlog"]
    assert status["last_24h"]["valued"] == 1 and status["feed"]["imported_at"]


def test_worker_budget_skip_rescreens(app):
    from app.services.ai_budget import AIBudgetExceeded

    pool = app.state.worker_pool
    seen = []
    pool.on_budget_skip = lambda lead: seen.append(lead) or True

    async def boom(lead):
        raise AIBudgetExceeded("all")

    pool.process_lead = boom

    async def run():
        pool._running = True
        pool.queue.put_nowait(_lead(7))
        task = asyncio.create_task(pool._worker_loop(0))
        while not seen:
            await asyncio.sleep(0.01)
        pool._running = False
        task.cancel()

    asyncio.run(run())
    assert seen and pool.stats["budget_skip_rescreened"] == 1


def test_unreadable_posts_do_not_use_the_hourly_screen_slots(app):
    screener = app.state.free_screener
    screener.settings.free_screen_per_hour = 1
    assert not screener.submit(_lead(1, text="gm everyone, who's around tonight?"))
    assert screener.status()["last_hour"] == 0 and screener.stats["unreadable_no_price"] == 1


def test_price_formats_ingest_accepts_are_read():
    from app.services.free_screen import parse_price, search_phrase

    assert parse_price("[Embed 1]\nTitle: Pokemon Surging Sparks ETB\nPrice: 45.00") == 45.0
    assert parse_price("Lego 75192 now 499.99 at Amazon") == 499.99
    assert parse_price("RRP £60, yours for £35") == 35.0
    assert parse_price("was 80.00 now 45.00") == 45.0
    assert parse_price("20% off everything") is None
    assert search_phrase("Lego 75192 now 499.99 at Amazon") == "Lego 75192 Amazon"


def test_ebay_blocked_keeps_lead_unscreened_and_no_sales_drops_it(app, monkeypatch):
    screener, backlog = app.state.free_screener, app.state.claude_backlog
    backlog.ai_paused = lambda: True
    result = {"value": ([], False)}

    async def checked(query, **kw):
        return result["value"]

    monkeypatch.setattr(free_screen, "fetch_ebay_uk_sold_comps_checked", checked)
    assert asyncio.run(screener.screen(_lead(1)))  # eBay blocked: Claude researches it from scratch
    result["value"] = ([SoldCompItem(price_gbp=50.0)], True)
    assert not asyncio.run(screener.screen(_lead(2)))  # eBay readable but no market: dropped
    pending = backlog.pending()
    assert len(pending) == 1 and pending[0]["screened"] is False and pending[0]["est_profit_gbp"] is None
    assert screener.stats["kept_for_claude_unscreened"] == 1 and screener.stats["no_ebay_sales"] == 1


def test_ebay_down_skips_lookups_without_using_slots(app, monkeypatch):
    screener, backlog = app.state.free_screener, app.state.claude_backlog
    backlog.ai_paused = lambda: True
    for _ in range(5):
        screener._ebay_recent.append(False)
    screener._ebay_last_try = __import__("time").monotonic()
    assert screener.ebay_down()
    assert screener.submit(_lead(3)) and screener.status()["last_hour"] == 0
    assert backlog.pending()[0]["screened"] is False


def test_screened_leads_outrank_and_are_not_evicted_by_unscreened(app):
    backlog = app.state.claude_backlog
    backlog.settings.backlog_max_pending = 2
    assert backlog.offer(_lead(1), buy_price=10, query="aaaaaa", est_profit=None)
    assert backlog.offer(_lead(2), buy_price=10, query="bbbbbb", est_profit=35)
    assert backlog.offer(_lead(3), buy_price=10, query="cccccc", est_profit=None)  # replaces the older unscreened
    pending = backlog.pending()
    assert pending[0]["est_profit_gbp"] == 35 and pending[0]["screened"]
    assert [p["search_query"] for p in pending if not p["screened"]] == ["cccccc"]
    assert backlog.offer(_lead(5), buy_price=10, query="eeeeee", est_profit=50)  # screened evicts unscreened
    assert [p["est_profit_gbp"] for p in backlog.pending()] == [50, 35]


def test_cheap_unscreened_leads_are_not_kept(app):
    screener, backlog = app.state.free_screener, app.state.claude_backlog
    assert not screener._keep_unscreened(backlog, _lead(9), 1.2, "Mawile 78 122")
    assert screener.stats["unscreened_too_cheap"] == 1 and backlog.pending() == []


def test_browse_api_asks_price_leads_when_sold_results_are_blocked(app, monkeypatch):
    screener, backlog = app.state.free_screener, app.state.claude_backlog
    backlog.ai_paused = lambda: True

    async def blocked(query, **kw):
        return [], False

    class FakeBrowse:
        enabled = True
        stats = {"ok": 1}

        async def asking_prices(self, query, limit=20):
            return [110.0, 115.0, 120.0, 140.0, 200.0]

    monkeypatch.setattr(free_screen, "fetch_ebay_uk_sold_comps_checked", blocked)
    screener.browse = FakeBrowse()
    assert asyncio.run(screener.screen(_lead(1)))  # lower-quartile ask £110 vs £45 buy: ~£50 after fees
    pending = backlog.pending()
    assert pending[0]["screened"] and 40 < pending[0]["est_profit_gbp"] < 60
    assert screener.stats["priced_from_asks"] == 1 and screener.status()["browse_api"] is True


def test_cautious_resale_and_cheap_posts_skip_lookups(app):
    from app.services.ebay_browse import EbayBrowse, cautious_resale

    assert cautious_resale([50, 10, 20, 30, 40]) == 20 and cautious_resale([10, 20]) is None
    assert EbayBrowse(app.state.settings).enabled is False  # no keys: off
    screener = app.state.free_screener
    assert not screener.submit(_lead(5, text="Title: LEGO keyring single\nPrice: 4.99"))
    assert screener.stats["too_cheap_to_check"] == 1 and screener.status()["last_hour"] == 0


def test_sold_results_are_cached_for_repeat_posts(monkeypatch):
    import httpx

    from app.services import ebay_uk

    monkeypatch.setattr(ebay_uk, "PAGE_READS", True), monkeypatch.setattr(ebay_uk, "DIRECT_FALLBACK", True)  # not whatever the app made before this left
    monkeypatch.setattr(ebay_uk, "COMPSAPI", None)
    calls = []
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, text="<html><body>no results here</body></html>")

    async def go():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        first = await ebay_uk.fetch_ebay_uk_sold_comps_checked("Lego 75192  Falcon", http_client=client)
        second = await ebay_uk.fetch_ebay_uk_sold_comps_checked("lego 75192 falcon", http_client=client)
        await client.aclose()
        return first, second

    first, second = asyncio.run(go())
    assert first == ([], True) and second == ([], True) and len(calls) == 1

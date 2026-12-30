"""Tests for high-value fast-selling eBay focus and the upgraded two-server comparison."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.models import AppSettings, Deal, DiscordChannel, ServerPost
from app.schemas import IngestPayload, SoldCompItem
from app.services import ebay_uk
from app.services.channel_picker import ChannelPicker
from app.services.second_server import MAIN, SAMPLE_PER_DAY, SECOND, ServerCompare
from app.services.worker import should_notify_deal


def _payload(guild: str, channel: str, title: str, price: float, url: str, at: datetime, msg_id: str) -> IngestPayload:
    return IngestPayload.model_validate({
        "guild_name": guild,
        "channel_id": f"ch-{channel}",
        "channel_name": channel,
        "category_name": "Monitors",
        "message_id": msg_id,
        "timestamp": at.isoformat(),
        "content": "",
        "embeds": [{"title": title, "description": f"Price: £{price:.2f}\n{url}", "url": url}],
    })


def _deal(
    *,
    title: str,
    buy: float,
    sold: float,
    net: float,
    roi: float,
    sold_30d: int | None,
    category: str = "trading_cards",
    channel: str = "pokemon-aio-scraper",
    qualified: bool = True,
    url: str = "https://www.smythstoys.com/uk/en-gb/p/12345",
    ingested_at: datetime | None = None,
) -> Deal:
    return Deal(
        title=title,
        buy_price_gbp=buy,
        avg_sold_price_gbp=sold,
        fee_amount_gbp=round(sold * 0.13, 2),
        net_profit_gbp=net,
        net_roi_pct=roi,
        best_exit_net_gbp=net,
        best_exit_roi_pct=roi,
        sold_30d_count=sold_30d,
        category=category,
        channel_name=channel,
        channel_id=f"ch-{channel}",
        guild_name="Main Server",
        qualified=qualified,
        buy_url=url,
        retailer="Smyths",
        ingested_at=ingested_at or datetime.now(timezone.utc),
    )


def test_second_server_category_breakdown_verdict_and_privacy(app):
    sf = app.state.session_factory
    app.state.settings.second_server = "Other Group"
    cmp = ServerCompare(sf, app.state.settings)
    t0 = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)
    t_count = t0 + timedelta(days=4)
    t_end = t_count + timedelta(days=6)

    # Settle both servers and backdate counts_from to simulate a 6-day continuous window
    from app.models import ServerSpan
    from sqlalchemy import select as sqla_select

    cmp.hear(SECOND, _payload("Other Group", "tcg-drops", "Pokemon Prismatic ETB", 49.99, "https://www.argos.co.uk/product/1111111", t0, "m1"), now=t0)
    cmp.hear(MAIN, _payload("Main Server", "pokemon-aio-scraper", "Pokemon Prismatic ETB", 49.99, "https://www.argos.co.uk/product/1111111", t0, "m2"), now=t0)
    cmp.flush(now=t0)
    with sf() as db:
        span = db.execute(sqla_select(ServerSpan)).scalar_one()
        span.counts_from = t0 - timedelta(days=6)
        db.commit()

    # Counting period: unique LEGO and TCG offers on second server + matching main deal
    t_count = t0 + timedelta(minutes=10)
    t_end = t0 + timedelta(minutes=20)
    cmp.hear(MAIN, _payload("Main Server", "pokemon-aio-scraper", "Pokemon Destined Rivals Booster Box", 140.0, "https://www.argos.co.uk/product/2222222", t_count, "m3"), now=t_count)
    cmp.hear(SECOND, _payload("Other Group", "lego-drops", "LEGO Star Wars 75389 Dark Falcon", 110.0, "https://www.argos.co.uk/product/3333333", t_count, "m4"), now=t_count)
    cmp.hear(SECOND, _payload("Other Group", "tcg-drops", "Pokemon Prismatic Booster Bundle", 24.99, "https://www.argos.co.uk/product/4444444", t_end, "m5"), now=t_end)
    cmp.hear(MAIN, _payload("Main Server", "pokemon-aio-scraper", "Pokemon Destined Rivals Booster Box", 140.0, "https://www.argos.co.uk/product/5555555", t_end, "m6"), now=t_end)
    cmp.flush(now=t_end)

    with sf() as db:
        db.add(_deal(
            title="Pokemon Destined Rivals Booster Box",
            buy=140.0, sold=220.0, net=55.0, roi=39.3, sold_30d=12,
            category="trading_cards", channel="pokemon-aio-scraper",
            url="https://www.argos.co.uk/product/2222222", ingested_at=t_count + timedelta(minutes=2),
        ))
        db.add(_deal(
            title="Pokemon Prismatic Booster Bundle",
            buy=24.99, sold=75.0, net=38.0, roi=152.0, sold_30d=18,
            category="trading_cards", channel="pokemon-aio-scraper",
            url="https://www.argos.co.uk/product/4444444", ingested_at=t_count + timedelta(minutes=4),
        ))
        db.commit()

    report = cmp.report(now=t_end + timedelta(minutes=5))
    assert report["counting"] is True
    assert report["verdict"]["ready"] is True
    assert report["winners"]["high_fast_only_second"] >= 1
    cats = {c["key"]: c for c in report["by_category"]}
    assert "lego_toys" in cats and cats["lego_toys"]["only_second"] == 1
    assert "trading_cards" in cats and cats["trading_cards"]["only_second"] == 1
    assert report["main_top_channels"]
    assert report["main_top_channels"][0]["name"] == "pokemon-aio-scraper"

    # Privacy: public() strips titles, prices, and channel names
    pub = cmp.public()
    assert "only_second" not in pub
    assert "main_top_channels" not in pub
    assert all("name" not in c and "category" not in c for c in pub["channels"])
    assert "by_category" in pub


@pytest.mark.asyncio
async def test_second_server_sampler_respects_reserve_and_daily_cap(app, monkeypatch):
    sf = app.state.session_factory
    app.state.settings.second_server = "Other Group"
    cmp = ServerCompare(sf, app.state.settings)
    now = datetime(2027, 1, 10, 12, 0, tzinfo=timezone.utc)

    # Seed 22 unique £30+ offers from the second server
    with sf() as db:
        for i in range(22):
            db.add(ServerPost(
                server=cmp._mark(SECOND), channel=1, key=f"argos:{i}", product=f"lego {75300 + i}",
                title=f"LEGO Star Wars {75300 + i} Collector Set", shop="Argos", price_gbp=40.0 + i,
                news=True, counts=True, settles=True, first_at=now - timedelta(hours=2), last_at=now - timedelta(hours=2),
                on_main=0, in_app=False, category="lego_toys",
            ))
        db.commit()

    # 1) When spare() == 0 (60% reserve), sampler must refuse without calling eBay
    called = []

    async def fake_fetch(query, max_items=60, paid_fallback=True):
        called.append(query)
        today = now.date().isoformat()
        return [
            SoldCompItem(title="LEGO Star Wars 75300 Collector Set New Sealed", price_gbp=95.0, sold_date=today, url="https://www.ebay.co.uk/itm/1"),
            SoldCompItem(title="LEGO Star Wars 75300 Collector Set Brand New", price_gbp=98.0, sold_date=today, url="https://www.ebay.co.uk/itm/2"),
            SoldCompItem(title="LEGO Star Wars 75300 Collector Set Sealed", price_gbp=96.0, sold_date=today, url="https://www.ebay.co.uk/itm/3"),
        ], True

    monkeypatch.setattr(ebay_uk, "fetch_ebay_uk_sold_comps_checked", fake_fetch)
    monkeypatch.setattr(ebay_uk, "is_cached", lambda q: False)

    no_spare = SimpleNamespace(paid_plan=True, spare=lambda: 0)
    res_blocked = await cmp.sample_unique_on_ebay(comps_api=no_spare, now=now)
    assert res_blocked["checked"] == 0
    assert "60% reserve" in res_blocked["note"]
    assert not called

    # 2) With spare searches available, checks 10 per batch and caps strictly at SAMPLE_PER_DAY (20)
    with_spare = SimpleNamespace(paid_plan=True, spare=lambda: 40)
    res1 = await cmp.sample_unique_on_ebay(comps_api=with_spare, now=now)
    assert res1["checked"] == 10
    assert res1["left_today"] == SAMPLE_PER_DAY - 10
    res2 = await cmp.sample_unique_on_ebay(comps_api=with_spare, now=now)
    assert res2["checked"] == 10
    assert res2["left_today"] == 0
    assert cmp.sample_budget_left(now) == 0

    # 3) Third call same day does nothing
    res_again = await cmp.sample_unique_on_ebay(comps_api=with_spare, now=now)
    assert res_again["checked"] == 0
    assert "Daily limit reached" in res_again["note"]


@pytest.mark.asyncio
async def test_second_server_ai_rank_prioritizes_best_leads_without_web_search(app, monkeypatch):
    from app.services import gemini_triage

    sf = app.state.session_factory
    app.state.settings.second_server = "Other Group"
    app.state.settings.gemini_api_key = "test-key"
    cmp = ServerCompare(sf, app.state.settings)
    now = datetime(2027, 1, 10, 12, 0, tzinfo=timezone.utc)

    with sf() as db:
        low = ServerPost(
            server=cmp._mark(SECOND), channel=1, key="argos:low", product="toaster x1",
            title="Ordinary Branded Toaster 2000", shop="Argos", price_gbp=120.0,
            news=True, counts=True, settles=True, first_at=now - timedelta(hours=1), last_at=now - timedelta(hours=1),
            on_main=0, in_app=False, category="retail_tech",
        )
        high = ServerPost(
            server=cmp._mark(SECOND), channel=1, key="argos:high", product="pokemon etb",
            title="Pokemon Prismatic Evolutions Elite Trainer Box", shop="Argos", price_gbp=49.99,
            news=True, counts=True, settles=True, first_at=now - timedelta(hours=1), last_at=now - timedelta(hours=1),
            on_main=0, in_app=False, category="trading_cards",
        )
        db.add_all([low, high])
        db.commit()
        low_id, high_id = low.id, high.id

    budget_calls = []

    class FakeBudget:
        def check(self, *, search: bool):
            budget_calls.append(("check", search))

        def record(self, response, *, searched: bool, model: str = ""):
            budget_calls.append(("record", searched, model))
            return 0.0002

    def fake_gemini(api_key, model, prompt):
        return SimpleNamespace(text=f'[{{"id": {low_id}, "score": 2, "note": "Common appliance"}}, {{"id": {high_id}, "score": 10, "note": "Hyped sealed Pokemon ETB"}}]')

    monkeypatch.setattr(gemini_triage, "_call_gemini_text", fake_gemini)

    res = await cmp.ai_rank_unique(ai_budget=FakeBudget(), now=now)
    assert res["ranked"] == 2
    assert res["top_hits"] == 1
    assert ("check", False) in budget_calls
    assert any(c[0] == "record" and c[1] is False for c in budget_calls)  # strictly no web search

    # Sampler with limit=1 must pick the AI 10/10 item even though the toaster had a higher price
    queried = []

    async def fake_fetch(query, max_items=60, paid_fallback=True):
        queried.append(query)
        return [], True

    monkeypatch.setattr(ebay_uk, "fetch_ebay_uk_sold_comps_checked", fake_fetch)
    monkeypatch.setattr(ebay_uk, "is_cached", lambda q: False)
    await cmp.sample_unique_on_ebay(comps_api=SimpleNamespace(paid_plan=True, spare=lambda: 10), limit=1, now=now)
    assert len(queried) == 1
    assert "prismatic" in queried[0].lower() or "pokemon" in queried[0].lower()


def test_dashboard_high_value_filter_and_value_sort(app, client):
    sf = app.state.session_factory
    now = datetime.now(timezone.utc)
    with sf() as db:
        db.add(_deal(title="Fast Big Flip Pokemon ETB", buy=50.0, sold=120.0, net=45.0, roi=90.0, sold_30d=15,
                     url="https://www.smythstoys.com/uk/en-gb/p/1", ingested_at=now - timedelta(minutes=10)))
        db.add(_deal(title="High Ticket Console £35 Profit", buy=150.0, sold=215.0, net=35.0, roi=23.3, sold_30d=10,
                     url="https://www.smythstoys.com/uk/en-gb/p/4", ingested_at=now - timedelta(minutes=8)))
        db.add(_deal(title="Slow Big Flip Collector Box", buy=50.0, sold=130.0, net=50.0, roi=100.0, sold_30d=1,
                     url="https://www.smythstoys.com/uk/en-gb/p/2", ingested_at=now - timedelta(minutes=5)))
        db.add(_deal(title="Fast Small Flip Booster Pack", buy=20.0, sold=45.0, net=18.0, roi=90.0, sold_30d=25,
                     url="https://www.smythstoys.com/uk/en-gb/p/3", ingested_at=now - timedelta(minutes=1)))
        db.commit()

    r_hv = client.get("/?filter=high_value")
    assert r_hv.status_code == 200
    assert "Fast Big Flip Pokemon ETB" in r_hv.text
    assert "High Ticket Console £35 Profit" in r_hv.text  # £30+ net & 3+ sold/30d qualifies even under 40% ROI
    assert "Slow Big Flip Collector Box" not in r_hv.text
    assert "Fast Small Flip Booster Pack" not in r_hv.text

    r_val = client.get("/?sort=value")
    assert r_val.status_code == 200
    pos_fast_big = r_val.text.index("Fast Big Flip Pokemon ETB")
    pos_slow_big = r_val.text.index("Slow Big Flip Collector Box")
    pos_fast_small = r_val.text.index("Fast Small Flip Booster Pack")
    assert pos_fast_big < pos_fast_small
    assert pos_fast_big < pos_slow_big


def test_notify_fast_sellers_only_and_channel_quality_metrics(app, client):
    sf = app.state.session_factory
    rt_fast_only = AppSettings(
        min_roi_pct=25.0, min_net_profit_gbp=15.0, notify_high_roi=True,
        notify_min_tier="watchlist", notify_fast_sellers_only=True,
    )
    slow_deal = _deal(title="Slow Item", buy=40.0, sold=90.0, net=32.0, roi=80.0, sold_30d=1)
    fast_deal = _deal(title="Fast Item", buy=40.0, sold=90.0, net=32.0, roi=80.0, sold_30d=8)

    assert should_notify_deal(slow_deal, rt_fast_only)[0] is False
    assert should_notify_deal(fast_deal, rt_fast_only)[0] is True

    # Saving toggle via POST /alerts
    resp = client.post("/alerts", data={"notify_high_roi": "1", "notify_min_tier": "watchlist", "notify_fast_sellers_only": "1"})
    assert resp.status_code == 200
    assert 'name="notify_fast_sellers_only"' in resp.text

    # ChannelPicker fast_winners and high_value_winners
    now = datetime.now(timezone.utc)
    with sf() as db:
        db.add(DiscordChannel(id="1001", name="pokemon-aio-scraper", category="TCG", guild="Main", position=1, last_seen=now, override=""))
        db.add(_deal(title="Winner Fast £45", buy=50.0, sold=120.0, net=45.0, roi=90.0, sold_30d=12, channel="pokemon-aio-scraper", ingested_at=now))
        db.add(_deal(title="Winner Fast £18", buy=30.0, sold=60.0, net=18.0, roi=60.0, sold_30d=6, channel="pokemon-aio-scraper", ingested_at=now))
        db.add(_deal(title="Winner Slow £40", buy=50.0, sold=110.0, net=40.0, roi=80.0, sold_30d=1, channel="pokemon-aio-scraper", ingested_at=now))
        db.commit()

    picker = ChannelPicker(sf, enabled=True, min_profit=lambda: 15.0)
    cat = {c["name"]: c for c in picker.catalogue()}
    assert cat["pokemon-aio-scraper"]["winners"] == 3
    assert cat["pokemon-aio-scraper"]["fast_winners"] == 2
    assert cat["pokemon-aio-scraper"]["high_value_winners"] == 1


def test_second_server_sample_check_and_ai_rank_endpoints(app, client):
    app.state.settings.second_server = "Other Group"
    r1 = client.post("/settings/second-server/sample-check", follow_redirects=True)
    assert r1.status_code == 200
    assert "Second Discord server" in r1.text
    r2 = client.post("/settings/second-server/ai-rank", follow_redirects=True)
    assert r2.status_code == 200
    assert "Second Discord server" in r2.text

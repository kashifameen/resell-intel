"""Gemini spend control: per-call cost estimate, monthly cap, eBay-only pricing and the free no-price pre-filter."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.models import AppSettings
from app.schemas import IngestPayload, NormalizedLead, SoldCompItem
from app.services.ai_budget import AIBudget, AIBudgetExceeded, response_usage
from app.services.normalizer import lacks_price_signal, normalize_ingest_payload
from app.services.research import MarketResearchEngine

RUNTIME = AppSettings(id=1, min_roi_pct=25.0, min_net_profit_gbp=15.0, platform_fee_pct=13.0, default_shipping_gbp=4.5, ignored_channels="")


def _resp(text: str = "{}", tin: int = 0, tout: int = 0, queries: int = 0):
    return SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(prompt_token_count=tin, candidates_token_count=tout),
        candidates=[SimpleNamespace(grounding_metadata=SimpleNamespace(web_search_queries=["q"] * queries))],
    )


def _clock(day: int, month: int = 11, hour: int = 23):  # November: 30 days; 23:00 = whole day released
    return lambda: datetime(2026, month, day, hour, 0, tzinfo=timezone.utc)


def test_response_usage_and_cost(test_settings):
    assert response_usage(_resp(tin=1000, tout=500, queries=3), searched=True) == (1000, 500, 3)
    assert response_usage(_resp(tin=10), searched=True)[2] == 1  # a grounded call is never free
    assert response_usage(SimpleNamespace(text="x"), searched=False) == (0, 0, 0)  # fakes without metadata

    budget = AIBudget(test_settings.model_copy(update={"ai_monthly_budget_usd": 10.0}))
    cost = budget.record(_resp(tin=1_000_000, tout=1_000_000, queries=2), searched=True)
    assert cost == pytest.approx(0.10 + 0.40 + 2 * 0.035)
    status = budget.status()
    assert status["calls_today"] == 1 and status["searches_today"] == 2


def test_daily_allowance_pauses_searches_then_everything(app, test_settings):
    settings = test_settings.model_copy(update={"ai_monthly_budget_usd": 3.0})  # 30-day month: $0.10/day
    alerts: list[str] = []

    async def alert(title, body):
        alerts.append(title)

    budget = AIBudget(settings, app.state.session_factory, alert=alert, clock=_clock(1))
    assert budget.allowance_today() == pytest.approx(0.10)
    for _ in range(2):  # 2 searches = $0.07: search fees now past half the allowance
        budget.check(search=True)
        budget.record(_resp(), searched=True)
    with pytest.raises(AIBudgetExceeded) as exc:
        budget.check(search=True)
    assert exc.value.kind == "search"
    budget.check(search=False)  # the cheap eBay-priced path keeps the other half
    budget.record(_resp(tin=350_000), searched=False)  # $0.105 now
    with pytest.raises(AIBudgetExceeded) as exc:
        budget.check(search=False)
    assert exc.value.kind == "all"
    assert budget.status()["paused"] is True and budget.status()["blocked_today"] == 2

    # A restart keeps today's spend (persisted per day)
    again = AIBudget(settings, app.state.session_factory, clock=_clock(1))
    assert again.status()["spent_usd_today"] == pytest.approx(0.105)

    # Next day: yesterday's overspend comes out of the rest of the month, and searches run again
    tomorrow = AIBudget(settings, app.state.session_factory, clock=_clock(2))
    assert tomorrow.allowance_today() == pytest.approx((3.0 - 0.105) / 29)
    tomorrow.check(search=True)


def test_search_pause_is_separate_from_full_stop(test_settings):
    settings = test_settings.model_copy(update={"ai_monthly_budget_usd": 3.0})
    budget = AIBudget(settings, clock=_clock(1))
    budget.record(_resp(), searched=True)
    budget.record(_resp(), searched=True)  # $0.07 of search fees: past half of $0.10
    with pytest.raises(AIBudgetExceeded) as exc:
        budget.check(search=True)
    assert exc.value.kind == "search"
    budget.check(search=False)  # cheap calls still allowed
    assert budget.status()["searches_paused"] is True and budget.status()["paused"] is False


def test_allowance_is_released_hour_by_hour(test_settings):
    settings = test_settings.model_copy(update={"ai_monthly_budget_usd": 3.0})
    early = AIBudget(settings, clock=_clock(1, hour=5))  # 6 of 24 hours released
    assert early.allowance_so_far() == pytest.approx(0.10 * 6 / 24)
    early.record(_resp(tin=250_000), searched=False)  # $0.025 = all released so far
    with pytest.raises(AIBudgetExceeded):
        early.check(search=False)


def test_no_cap_when_budget_zero(test_settings):
    budget = AIBudget(test_settings.model_copy(update={"ai_monthly_budget_usd": 0}), clock=_clock(1))
    budget.record(_resp(queries=1000), searched=True)
    budget.check(search=True)


class _Models:
    def __init__(self):
        self.calls: list[dict] = []

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "search": bool(getattr(config, "tools", None))})
        if len(self.calls) == 1:
            return _resp(json.dumps({
                "is_product_lead": True, "category": "clothes", "title": "Barbour Bedale Wax Jacket Olive",
                "brand": "Barbour", "sku": "MWX0018", "buy_price_gbp": 60.0, "retailer": "Vinted",
                "buy_url": "https://www.vinted.co.uk/items/1", "search_query": "Barbour Bedale wax jacket olive",
            }), tin=900, tout=120)
        if len(self.calls) == 2:
            return _resp(json.dumps({"matches": [0, 1, 2], "reason": "same jacket"}), tin=400, tout=20)
        return _resp(json.dumps({"avg_sold_price_gbp": 120.0, "comps": []}), tin=1500, tout=400, queries=2)


def _lead() -> NormalizedLead:
    return NormalizedLead(
        guild_name="g", channel_name="vinted-finds", channel_id="1", timestamp="2026-12-12T12:00:00Z",
        unified_text="Barbour Bedale £60 https://www.vinted.co.uk/items/1", urls=["https://www.vinted.co.uk/items/1"],
        canonical_url="https://vinted.co.uk/items/1", dedup_hash="h", item_fingerprint="f",
    )


SOLD = [
    SoldCompItem(marketplace="eBay UK", sold_date="10 Dec 2026", condition="Used", price_gbp=p,
                 title=f"Barbour Bedale wax jacket olive {n}", url=f"https://www.ebay.co.uk/itm/12345678{n}")
    for n, p in enumerate((110.0, 125.0, 140.0))
]


@pytest.mark.asyncio
async def test_matching_ebay_sales_skip_the_paid_search(test_settings, monkeypatch):
    async def _sold(query, **kw):
        return [c.model_copy() for c in SOLD]

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _sold)
    models = _Models()
    budget = AIBudget(test_settings.model_copy(update={"ai_monthly_budget_usd": 10.0}))
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=models), budget=budget)

    result = await engine.analyze_lead(_lead(), RUNTIME)

    assert [c["search"] for c in models.calls] == [False, False]  # extraction + photo/title match only
    assert result.research.avg_sold_price_gbp == 125.0  # median of the matching sales
    assert result.research.price_basis == "verified"
    assert "eBay UK sold listings" in result.research.model_used
    assert budget.status()["searches_today"] == 0 and budget.status()["calls_today"] == 2


@pytest.mark.asyncio
async def test_search_used_when_ebay_has_nothing_and_skipped_past_budget(test_settings, monkeypatch):
    async def _none(query, **kw):
        return []

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _none)
    models = _Models()
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=models))
    await engine.analyze_lead(_lead(), RUNTIME)
    # no eBay sales => no relevance check; the grounded search is the only way to price it
    assert [c["search"] for c in models.calls] == [False, True]

    # Same lead once today's search allowance is spent: skipped before any grounded call
    models.calls.clear()
    spent = AIBudget(test_settings.model_copy(update={"ai_monthly_budget_usd": 3.0}), clock=_clock(1))
    spent.record(_resp(), searched=True)
    spent.record(_resp(), searched=True)
    engine.budget = spent
    with pytest.raises(AIBudgetExceeded):
        await engine.analyze_lead(_lead(), RUNTIME)
    assert [c["search"] for c in models.calls] == [False]


def _payload(content: str, attachments: list[str] | None = None) -> IngestPayload:
    return IngestPayload(
        guild_name="g", channel_name="deals", channel_id="1", message_id="m1",
        content=content, embeds=[], attachments=attachments or [], timestamp="2026-12-12T12:00:00Z",
    )


def test_posts_without_a_price_never_reach_gemini():
    assert lacks_price_signal("Check this out https://www.argos.co.uk/product/123 restock live", has_images=False)
    assert not lacks_price_signal("Ninja AF300 £89.99 at Argos", has_images=False)
    assert not lacks_price_signal("Price: 12.50 at Tesco", has_images=False)
    assert not lacks_price_signal("75% off in Boots", has_images=False)
    assert not lacks_price_signal("Clearance find in Tesco", has_images=True)  # price may be on the sticker

    lead, reason = normalize_ingest_payload(_payload("Restock live now https://www.argos.co.uk/product/123"))
    assert lead is None and reason == "no_price"
    lead, reason = normalize_ingest_payload(_payload("LEGO 10311 now £24.99 https://www.argos.co.uk/product/123"))
    assert lead is not None and reason is None


def test_health_reports_ai_budget(anon_client):
    data = anon_client.get("/health").json()
    assert "spent_usd_month" in data["ai_budget"] and "searches_paused" in data["ai_budget"]


def test_settings_page_shows_spend_and_channel_activity(client):
    headers = {"X-API-Key": "super-secret-ingest-key"}
    client.post("/api/ingest", headers=headers, json={"channel_name": "pound-deals", "channel_id": "555",
                                                      "content": "nice weather today"})
    page = client.get("/settings").text
    assert 'id="ai-budget"' in page and "Gemini spend" in page
    assert 'id="channel-activity"' in page and "#pound-deals" in page and "555" in page


@pytest.mark.asyncio
async def test_no_more_ai_when_even_the_best_ebay_sale_misses_the_bar(test_settings, monkeypatch):
    cheap = [c.model_copy(update={"price_gbp": p}) for c, p in zip(SOLD, (55.0, 62.0, 70.0))]

    async def _sold(query, **kw):
        return [c.model_copy() for c in cheap]

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _sold)
    models = _Models()
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=models))
    bar30 = AppSettings(id=1, min_roi_pct=25.0, min_net_profit_gbp=30.0, platform_fee_pct=13.0, default_shipping_gbp=4.5, ignored_channels="")

    result = await engine.analyze_lead(_lead(), bar30)  # bought at £60: selling at £70 can't make £30

    assert len(models.calls) == 1  # extraction only: no photo-match call, no search
    assert result.roi.qualified is False and result.research.avg_sold_price_gbp == 62.0


def test_research_model_is_costed_at_its_own_rates(test_settings):
    budget = AIBudget(test_settings.model_copy(update={"ai_monthly_budget_usd": 10.0}))
    cheap = budget.record(_resp(tin=1_000_000), searched=False, model=test_settings.gemini_extraction_model)
    dear = budget.record(_resp(tin=1_000_000), searched=False, model=test_settings.gemini_research_model)
    assert cheap == pytest.approx(0.10) and dear == pytest.approx(0.50)


def test_retired_neon_model_and_old_env_names(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_REPORT_MODEL", "gemini-4-neon")
    s = Settings(_env_file=None)
    assert s.gemini_extraction_model == "gemini-3.5-flash-lite"
    assert s.gemini_research_model == "gemini-3.8-flash"  # neon refused, default used
    monkeypatch.setenv("GEMINI_RESEARCH_MODEL", "gemini-3.8-flash-002")
    assert Settings(_env_file=None).gemini_research_model == "gemini-3.8-flash-002"  # new name wins


def test_month_override_caps_one_month_only(test_settings):
    settings = test_settings.model_copy(
        update={"ai_monthly_budget_usd": 10.0, "ai_budget_month_overrides": "2026-12=6, 2027-02=bad",
                "ai_carry_forward_share": 0.0}
    )
    december = AIBudget(settings, clock=lambda: datetime(2026, 12, 13, 23, 0, tzinfo=timezone.utc))
    assert december.month_budget() == 6.0
    assert december.allowance_today() == pytest.approx(6.0 / 19)  # 13th..31st
    assert december.status()["budget_usd_month"] == 6.0
    assert AIBudget(settings, clock=_clock(5, month=1)).month_budget() == 10.0  # January back to the Pro credit
    assert AIBudget(settings, clock=_clock(5, month=2)).month_budget() == 10.0  # bad entry ignored


def test_default_december_cap_is_below_prepaid_credit():
    from app.config import Settings

    assert "2026-12=6" in Settings(_env_file=None).ai_budget_month_overrides


def test_carry_forward_releases_unspent_money_but_never_passes_the_cap(app, test_settings):
    from app.models import AIUsageDay

    settings = test_settings.model_copy(update={"ai_monthly_budget_usd": 6.0, "ai_budget_month_overrides": "",
                                                "ai_carry_forward_share": 0.34})
    with app.state.session_factory() as db:
        db.add(AIUsageDay(day="2026-11-10", cost_usd=1.0))  # 20 days gone, $1 spent: even pace would be $4
        db.commit()
    at_one_am = lambda: datetime(2026, 11, 21, 0, 0, tzinfo=timezone.utc)
    budget = AIBudget(settings, app.state.session_factory, clock=at_one_am)
    assert budget.carry_forward() == pytest.approx(3.0)
    assert budget.catch_up_today() == pytest.approx(3.0 * 0.34)
    assert budget.allowance_today() == pytest.approx(0.2 + 1.02)  # even daily share + catch-up
    assert budget.allowance_so_far() == pytest.approx(1.02 + 0.2 / 24)  # catch-up is there from midnight
    assert budget.status()["carry_forward_usd"] == pytest.approx(3.0)

    off = AIBudget(settings.model_copy(update={"ai_carry_forward_share": 0.0}), app.state.session_factory, clock=at_one_am)
    assert off.allowance_today() == pytest.approx(5.0 / 10)  # the old behaviour: spread over the days left
    assert off.allowance_so_far() == pytest.approx(0.5 / 24)

    last_day = AIBudget(settings, app.state.session_factory, clock=lambda: datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc))
    assert last_day.allowance_today() == pytest.approx(5.0)  # everything left, and not a penny more
    last_day.record(_resp(tin=50_000_000), searched=False)  # $5
    assert last_day.can_call(search=False) is False


def test_no_carry_forward_when_the_month_is_on_or_over_pace(app, test_settings):
    from app.models import AIUsageDay

    settings = test_settings.model_copy(update={"ai_monthly_budget_usd": 6.0, "ai_budget_month_overrides": ""})
    with app.state.session_factory() as db:
        db.add(AIUsageDay(day="2026-11-10", cost_usd=4.5))  # ahead of the $4 even pace
        db.commit()
    budget = AIBudget(settings, app.state.session_factory, clock=_clock(21))
    assert budget.carry_forward() == 0.0
    assert budget.allowance_today() == pytest.approx(1.5 / 10)

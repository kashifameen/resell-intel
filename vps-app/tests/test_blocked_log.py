"""Blocked and unpriced posts are kept for the next day's triage."""

import asyncio
from datetime import datetime, timezone

from app.models import BlockedPost
from app.schemas import NormalizedLead

TODAY = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
SHOP = "https://www.smythstoys.com/uk/en-gb/p/1234"


def _post(app, client, title, channel="argos-deals", content="", url=SHOP):
    embeds = [{"title": title, "url": url, "description": "Price: £40 thanks <@123456> or mail joe@example.com @joe_b"}] if title else []
    return client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json={
        "guild_name": "G", "channel_name": channel, "channel_id": channel, "timestamp": "2026-12-22T00:00:00Z",
        "content": content, "embeds": embeds}).json()


def test_a_blocked_post_is_kept_with_its_text_and_trigger_but_no_people(app, client):
    for _ in range(3):
        assert _post(app, client, "Nike Dunk Low Trainers UK 9")["reason"] == "excluded_category"
    data = client.get(f"/api/blocked?day={TODAY()}").json()
    assert data["by_reason"] == {"excluded_category": 1}
    post = data["posts"][0]
    assert post["times"] == 3 and post["why"] and "£40" in post["text"] and SHOP in post["text"]
    assert not any(x in str(data) for x in ("123456", "joe"))
    assert client.get("/api/blocked").json()["total"] == 0  # yesterday by default


def test_chat_without_a_link_and_skipped_channels_are_not_kept(app, client):
    app.state.worker_pool.blocked.add("deals", "non_product_chatter", "hello", "hello mate")
    app.state.worker_pool.blocked.add("vinted", "not_watched", "x", "https://a.co")
    app.state.worker_pool.blocked.add("deals", "duplicate_24h", "x", "https://a.co")
    assert client.get(f"/api/blocked?day={TODAY()}").json()["total"] == 0


def test_one_busy_channel_is_capped_and_old_days_are_cleared(app):
    log = app.state.worker_pool.blocked
    with app.state.session_factory() as db:
        db.add(BlockedPost(day="2020-01-01", fingerprint="old"))
        db.commit()
    for i in range(60):
        log.add("busy", "no_price", f"Thing {i}", "text")
    log.add("quiet", "no_price", "Thing", "text")
    groups = {g["channel"]: g["posts"] for g in log.report(TODAY())["by_reason_and_channel"]}
    assert groups == {"busy": 40, "quiet": 1}
    assert log.report("2020-01-01")["total"] == 0


def test_a_post_ebay_could_not_price_is_kept_too(app):
    pool = app.state.worker_pool
    pool.settings.deal_ai_enabled = False

    async def no_match(lead, runtime, speed=None):
        lead.not_priced, lead.sold_query = "not_priced_few_matches", "prizm marvel"
        return None

    pool.fast_price.price = no_match
    text = f"[Embed 1]\nTitle: Prizm Marvel Hobby Box\nURL: {SHOP}\nPrice: £200"
    lead = NormalizedLead(guild_name="G", channel_name="panini-uk-scraper", channel_id="1", unified_text=text, urls=[SHOP],
                          item_fingerprint="prizm", dedup_hash="h1", timestamp="2026-12-22T00:00:00Z")
    asyncio.run(pool.process_lead(lead))
    post = pool.blocked.report(TODAY())["posts"][0]
    assert (post["reason"], post["title"], post["why"]) == ("not_priced_few_matches", "Prizm Marvel Hobby Box", "searched: prizm marvel")


# ---- mistakes found by reading the first night's log (23 Dec) ----

GATE = ("[Embed 1]\nTitle: Extra Tall Pressure Fit Pet Gate - White\nURL: https://www.argos.co.uk/product/9561430\n"
        "Current Price: £24.00\nWas: ~~£60.00~~\nFooter: House of Resell In-House")


def test_an_unbranded_product_is_not_priced_from_other_makers_sales(app, monkeypatch):
    from app.models import Deal
    from app.services import fast_price
    from app.services.monitor_embed import is_unbranded
    from app.services.reprice import hide_unbranded

    assert is_unbranded(GATE) and not is_unbranded(GATE.replace("Title:", "Author: Shark\nTitle:"))
    assert not is_unbranded(GATE.replace("House of Resell In-House", "Zephyr"))

    async def never(*a, **k):
        raise AssertionError("no search should be spent")

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", never)
    lead = NormalizedLead(guild_name="G", channel_name="50-70-discount", channel_id="1", unified_text=GATE,
                          urls=["https://www.argos.co.uk/product/9561430"], item_fingerprint="g", dedup_hash="g", timestamp="")
    app.state.settings.fast_price_enabled = True
    assert asyncio.run(fast_price.FastPrice(app.state.settings).price(lead, None)) is None and lead.no_profit
    with app.state.session_factory() as db:
        for text in (GATE, GATE.replace("Title:", "Author: Shark\nTitle:")):
            db.add(Deal(title="x", raw_text=text, buy_price_gbp=24, avg_sold_price_gbp=90, net_profit_gbp=50, net_roi_pct=200,
                        fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=4))
        db.commit()
    assert hide_unbranded(app.state.session_factory) == 1 and hide_unbranded(app.state.session_factory) == 0


def test_a_shops_brick_built_blurb_is_not_a_built_set():
    from app.services.normalizer import is_unsealed_lego

    post = "[Embed 1]\nTitle: LEGO ONE PIECE Tony Tony Chopper 75643\nDescription: {}\nPrice: £38.99\nRetailer: Amazon"
    for blurb in ("BRICK-BUILT ONE PIECE FIGURE", "BRICK BUILT GAME PAKS", "once assembled it stands 19 cm tall"):
        assert not is_unsealed_lego(post.format(blurb))
    assert is_unsealed_lego(post.format("used, no box"))
    assert is_unsealed_lego(post.format("built once") + "\nURL: https://www.vinted.co.uk/items/1")
    assert is_unsealed_lego("Title: LEGO Titanic, built\nDescription: lovely")

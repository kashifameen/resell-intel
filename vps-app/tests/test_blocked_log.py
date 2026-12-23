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

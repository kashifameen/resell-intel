"""The free hourly deal feed (HotUKDeals RSS) goes through the same filters as a Discord post, with no AI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

from app.models import Deal
from app.routers.ingest import handle_payload
from app.services.deal_feeds import DealFeeds, parse_feed, to_payload
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import flatten_payload


def _item(guid, title, merchant, price, desc, hours_ago=1.0):
    pub = format_datetime(datetime.now(timezone.utc) - timedelta(hours=hours_ago))
    return (f'<item><category><![CDATA[Family & Kids]]></category><pepper:merchant name="{merchant}" price="£{price}"/>'
            f'<media:content medium="image" url="https://images.example.com/{guid}.jpg" width="100" height="100"/>'
            f"<title><![CDATA[{title}]]></title><description><![CDATA[<strong>£{price} - {merchant}</strong><br />"
            f"<p>{desc}</p>]]></description>"
            f"<link>https://www.hotukdeals.com/deals/{guid}?utm_source=rss&amp;utm_medium=rss</link>"
            f"<pubDate>{pub}</pubDate><guid>https://www.hotukdeals.com/deals/{guid}</guid></item>")


def _feed(*items):
    return ('<?xml version="1.0" encoding="UTF-8"?><rss xmlns:pepper="http://www.pepper.com/rss" '
            'xmlns:media="http://search.yahoo.com/mrss/" version="2.0"><channel><title>x</title>'
            + "".join(items) + "</channel></rss>")


class FakeClient:
    def __init__(self, xml):
        self.xml, self.calls = xml, []

    async def get(self, url, headers=None, follow_redirects=False):
        self.calls.append((url, headers))
        return SimpleNamespace(status_code=200, text=self.xml)


def test_parse_feed_reads_price_shop_and_old_price():
    rows = parse_feed(_feed(_item("lego-43270", "LEGO Disney Moana 2 43270 Canoe Set", "Currys", "31.99",
                                  "Currys clearance - £31.99, was £54.99 (save £23). Free Click &amp; Collect.")))
    row = rows[0]
    assert row["title"].startswith("LEGO Disney Moana") and row["merchant"] == "Currys"
    assert row["price"] == 31.99 and row["was_price"] == 54.99
    assert row["link"] == "https://www.hotukdeals.com/deals/lego-43270" and row["image"].endswith(".jpg")
    text, urls = flatten_payload(to_payload(row, "lego"))
    post = read_monitor_post(text, urls)
    assert post.price == 31.99 and post.was_price == 54.99 and post.product_url == row["link"]
    assert parse_feed("not xml") == []


@pytest.mark.asyncio
async def test_poll_sends_new_items_once_and_skips_old_ones_on_first_run(test_settings):
    seen = []

    async def handle(payload):
        seen.append(payload)
        return {"status": "queued"}

    xml = _feed(_item("a", "LEGO Icons 10311 Orchid", "Argos", "27.99", "was £44.99"),
                _item("b", "LEGO Old Deal 99999", "Argos", "10.00", "was £20", hours_ago=30))
    settings = test_settings.model_copy(update={"deal_feed_tags": "lego, bad tag!, pokemon", "deal_feed_trending": False})
    client = FakeClient(xml)
    feeds = DealFeeds(settings, handle, http_client=client)
    assert feeds.tags == ["lego", "pokemon"]
    counts = await feeds.poll()
    assert counts["new_items"] == 1 and counts["old_on_first_run"] == 1 and counts["feeds_read"] == 2
    assert seen[0].channel_name == "hotukdeals-lego-deals" and seen[0].guild_name == "HotUKDeals"
    assert "resell-intel-feed-reader" in client.calls[0][1]["User-Agent"]
    assert (await feeds.poll()).get("new_items", 0) == 0  # nothing new the next hour
    assert feeds.status()["feeds"] == 2 and feeds.status()["last_run"]


@pytest.mark.asyncio
async def test_feed_items_use_the_free_filters_and_the_hot_list(app):
    queued = []
    app.state.worker_pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    kettle = parse_feed(_feed(_item("k", "Russell Hobbs Kettle 1.7L", "Argos", "24.00", "was £30.00")))[0]
    assert await handle_payload(app, to_payload(kettle, "ninja")) == {"status": "ignored", "reason": "no_margin_at_rrp"}

    title = "Prismatic Evolutions Elite Trainer Box"
    with app.state.session_factory() as db:
        db.add(Deal(id="hw-1", guild_name="G", channel_name="pokemon-aio-scraper", channel_id="1", raw_text="x",
                    title=title, retailer="Argos", buy_url="https://www.argos.co.uk/p/1", buy_price_gbp=49.99,
                    avg_sold_price_gbp=110, fee_amount_gbp=14.3, net_profit_gbp=41.2, net_roi_pct=82, qualified=True,
                    ingested_at=datetime.now(timezone.utc) - timedelta(hours=60)))  # older than the 'also at' window
        db.commit()
    etb = parse_feed(_feed(_item("e", title, "Smyths", "49.99", "Back in stock at Smyths")))[0]
    assert (await handle_payload(app, to_payload(etb, "pokemon")))["status"] == "queued"
    deal = await app.state.worker_pool.process_lead(queued[0])  # answered from memory: no AI call
    assert deal is not None and deal.qualified and deal.channel_name == "hotukdeals-pokemon-deals"
    assert deal.buy_url == "https://www.hotukdeals.com/deals/e" and deal.retailer == "Smyths (via HotUKDeals)"


@pytest.mark.asyncio
async def test_trending_feed_is_read_first_and_vote_scores_are_stripped(test_settings):
    seen = []

    async def handle(payload):
        seen.append(payload)
        return {"status": "queued"}

    client = FakeClient(_feed(_item("t", "120° - LEGO Icons 10311 Orchid", "Argos", "27.99", "was £44.99")))
    feeds = DealFeeds(test_settings.model_copy(update={"deal_feed_tags": "lego,trending,lego"}), handle, http_client=client)
    assert feeds.tags == ["trending", "lego"]
    counts = await feeds.poll()
    assert client.calls[0][0].endswith("/rss/trending") and client.calls[1][0].endswith("/rss/tag/lego")
    assert counts["new_items"] == 1  # the same deal in a second feed is not sent twice
    assert seen[0].embeds[0].title == "LEGO Icons 10311 Orchid" and seen[0].channel_name == "hotukdeals-trending-deals"

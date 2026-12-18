"""Spend the AI budget where the money is: channel review feed, no-margin filter, hot list, one card per product."""

from __future__ import annotations


def test_channels_api_lists_names_and_counts(anon_client, app):
    app.state.channel_picker.store_catalogue("G", [{"id": "11", "name": "online-flips", "category": "Deals"},
                                                   {"id": "12", "name": "general-chat", "category": "Community"}])
    app.state.worker_pool.channels.record("12", "general-chat", "received")
    data = anon_client.get("/api/channels").json()
    by_name = {c["name"]: c for c in data["channels"]}
    assert by_name["online-flips"]["watch"] is True and by_name["general-chat"]["watch"] is False
    assert by_name["general-chat"]["posts_since_restart"] == 1
    assert "id" not in by_name["general-chat"] and data["summary"]["channels_known"] == 2


# ---------------------------------------------------------------- shared fixtures for the rest

from datetime import datetime, timedelta, timezone  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from app.models import Deal, SoldComp  # noqa: E402
from app.services.claude_backlog import is_backlog_junk  # noqa: E402
from app.services.prefilter import is_hype, no_margin_at_rrp  # noqa: E402
from app.services.product_memory import ProductMemory, same_product, title_tokens  # noqa: E402

RUNTIME = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=15.0)


def _embed(title, url, price, was=None):
    was_line = f"\nOld Price: £{was}" if was else ""
    return f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £{price}{was_line}"


def _lead(text, channel="restock-oos-monitor"):
    return SimpleNamespace(unified_text=text, urls=[], guild_name="G", channel_name=channel, channel_id="1")


def _deal(i, title, buy, sold, *, qualified, url="https://www.argos.co.uk/p/1", hours_ago=1.0, raw=None):
    net = sold - sold * 0.13 - 4.5 - buy
    d = Deal(id=i, guild_name="G", channel_name="pokemon-aio-scraper", channel_id="1",
             raw_text=raw or _embed(title, url, buy), title=title, retailer="Argos", buy_url=url, buy_price_gbp=buy,
             avg_sold_price_gbp=sold, fee_amount_gbp=sold * 0.13, net_profit_gbp=net, net_roi_pct=net / buy * 100,
             qualified=qualified, ingested_at=datetime.now(timezone.utc) - timedelta(hours=hours_ago))
    d.comps.append(SoldComp(marketplace="eBay UK", sold_date="10 Dec", condition="New", price_gbp=sold,
                            title=title, url="https://www.ebay.co.uk/itm/1"))
    return d


# ---------------------------------------------------------------- cannot beat the old price

def test_no_margin_rule():
    kettle = _embed("Russell Hobbs Kettle 1.7L", "https://www.argos.co.uk/p/2", "24.00", "30.00")
    assert no_margin_at_rrp(kettle, [], RUNTIME, "50-70-discount")
    deep = _embed("Shark Cordless Vacuum IZ300", "https://www.argos.co.uk/p/3", "90.00", "300.00")
    assert not no_margin_at_rrp(deep, [], RUNTIME, "70-90-discount")
    etb = _embed("Pokemon Prismatic Evolutions Elite Trainer Box", "https://www.argos.co.uk/p/4", "49.99")
    assert is_hype(etb) and not no_margin_at_rrp(etb, [], RUNTIME, "restock-oos-monitor")
    full_price = _embed("Bosch Cordless Drill 18V", "https://www.diy.com/p/5", "89.00")
    assert no_margin_at_rrp(full_price, [], RUNTIME, "restock-oos-monitor")
    assert not no_margin_at_rrp(full_price, [], RUNTIME, "online-flips")  # no old price outside a restock feed
    assert not no_margin_at_rrp("Great deal on a drill £89", [], RUNTIME, "restock-oos-monitor")  # not a monitor post


# ---------------------------------------------------------------- product memory

def test_same_product_is_strict():
    etb = title_tokens("Pokemon TCG Prismatic Evolutions Elite Trainer Box (sealed)")
    assert same_product(etb, title_tokens("Prismatic Evolutions ETB"))
    assert not same_product(etb, title_tokens("Prismatic Evolutions Booster Bundle"))
    assert not same_product(title_tokens("LEGO Star Wars 75375 Millennium Falcon"),
                            title_tokens("LEGO Star Wars 75376 Millennium Falcon"))
    assert not same_product(title_tokens("30th Celebration Ultra Premium Collection Day"),
                            title_tokens("30th Celebration Ultra Premium Collection Night"))


def test_restock_of_a_winner_becomes_a_deal_without_ai(app):
    title = "Prismatic Evolutions Elite Trainer Box"
    with app.state.session_factory() as db:
        db.add(_deal("win-1", title, 49.99, 110.0, qualified=True, hours_ago=30))
        db.commit()
    memory = ProductMemory(app.state.session_factory)
    restock = _lead(_embed(title, "https://www.argos.co.uk/p/1", "49.99"))
    assert memory.knows(restock.unified_text)
    result = memory.handle(restock, RUNTIME)
    assert result.action == "deal" and result.deal.qualified and result.deal.id != "win-1"
    assert result.deal.avg_sold_price_gbp == 110.0 and len(result.deal.comps) == 1
    assert "reused" in result.deal.price_basis_note and result.deal.stock_urgency == "Restock"
    assert memory.stats["hot_restock"] == 1
    # the same shop and price again within hours is the same post: no second card
    assert memory.handle(restock, RUNTIME).action == "skip"


def test_dearer_shop_is_added_to_the_card_and_shown(client, app):
    title = "Prismatic Evolutions Elite Trainer Box"
    with app.state.session_factory() as db:
        db.add(_deal("win-2", title, 44.99, 110.0, qualified=True, hours_ago=2))
        db.commit()
    memory = ProductMemory(app.state.session_factory)
    other = _lead(_embed(title, "https://www.johnlewis.com/etb/p9", "54.99"))
    assert memory.handle(other, RUNTIME).action == "also_at"
    assert memory.handle(other, RUNTIME).action == "also_at"  # not listed twice
    with app.state.session_factory() as db:
        assert [a["retailer"] for a in db.get(Deal, "win-2").also_at] == ["John Lewis"]
    assert "John Lewis £54.99" in client.get("/").text


def test_known_loser_is_skipped_and_a_cheaper_price_can_win(app):
    title = "Sony WH-1000XM5 Wireless Headphones Black"
    with app.state.session_factory() as db:
        db.add(_deal("lose-1", title, 209.0, 200.0, qualified=False, hours_ago=3))
        db.commit()
    memory = ProductMemory(app.state.session_factory)
    assert memory.handle(_lead(_embed(title, "https://www.currys.co.uk/p/1", "209.00")), RUNTIME).action == "skip"
    cheaper = memory.handle(_lead(_embed(title, "https://www.currys.co.uk/p/1", "120.00")), RUNTIME)
    assert cheaper.action == "deal" and cheaper.deal.qualified and cheaper.deal.buy_price_gbp == 120.0
    assert memory.handle(_lead(_embed("Bose QuietComfort Ultra Headphones", "https://www.currys.co.uk/p/2", "200")),
                         RUNTIME) is None  # unknown product: the AI path


def test_old_losers_are_forgotten(app):
    title = "Sony WH-1000XM5 Wireless Headphones Black"
    with app.state.session_factory() as db:
        db.add(_deal("lose-2", title, 209.0, 200.0, qualified=False, hours_ago=72))
        db.commit()
    assert not ProductMemory(app.state.session_factory).knows(_embed(title, "https://www.currys.co.uk/p/1", "209.00"))


# ---------------------------------------------------------------- winners-first feed

def test_feed_hides_disqualified_by_default_and_has_near_misses(client, app):
    with app.state.session_factory() as db:
        db.add_all([_deal("f-win", "LEGO Winner Set 11111", 40, 100, qualified=True),
                    _deal("f-near", "LEGO Nearly Set 22222", 40, 64, qualified=False),   # about £11 net
                    _deal("f-loss", "LEGO Loser Set 33333", 40, 30, qualified=False)])
        db.commit()
    page = client.get("/").text
    assert "LEGO Winner Set 11111" in page and "LEGO Loser Set 33333" not in page
    near = client.get("/?filter=near_miss").text
    assert "LEGO Nearly Set 22222" in near and "LEGO Loser Set 33333" not in near and "LEGO Winner Set 11111" not in near
    assert "LEGO Loser Set 33333" in client.get("/?hide_dq=0").text


# ---------------------------------------------------------------- Claude's backlog

def test_backlog_skips_consumables_keeps_brands():
    for junk in ("Glossier Lip Oil 5ml", "The Ordinary Niacinamide Serum", "Tefal 24cm Wok", "Dior Sauvage Eau de Parfum"):
        assert is_backlog_junk(junk), junk
    for keep in ("LEGO Icons 10311 Orchid", "Dyson Airwrap Complete", "Dior Sauvage Gift Set", "Pokemon Booster Bundle"):
        assert not is_backlog_junk(keep), keep


# ---------------------------------------------------------------- wired into ingest

HEADERS = {"X-API-Key": "super-secret-ingest-key"}


def test_ingest_drops_no_margin_posts_and_queues_known_winners(client, app):
    queued = []
    app.state.worker_pool.enqueue_nowait = lambda lead: queued.append(lead) or True

    def ingest(content, channel="argos-deals"):
        return client.post("/api/ingest", headers=HEADERS,
                           json={"channel_id": "5", "channel_name": channel, "content": content}).json()

    kettle = _embed("Russell Hobbs Kettle 1.7L", "https://www.argos.co.uk/product/21", "24.00", "30.00")
    assert ingest(kettle) == {"status": "ignored", "reason": "no_margin_at_rrp"}
    title = "Prismatic Evolutions Elite Trainer Box"
    with app.state.session_factory() as db:
        db.add(_deal("win-9", title, 49.99, 110.0, qualified=True, hours_ago=30))
        db.commit()
    assert ingest(_embed(title, "https://www.argos.co.uk/product/22", "49.99"))["status"] == "queued"
    assert app.state.worker_pool.stats["ingest_known_product"] == 1 and len(queued) == 1
    assert "product_memory" in client.get("/health").json()


def test_hidden_deals_do_not_make_a_channel_proven(app):
    with app.state.session_factory() as db:
        for i in range(3):
            d = _deal(f"trk-{i}", f"Tracker Item Number {i} Box", 25, 90, qualified=True)
            d.channel_name, d.status = "some-deals", "passed"
            db.add(d)
        db.commit()
    picker = app.state.channel_picker
    picker.refresh()
    assert picker.stats("some-deals") == (0, 0) and not picker.is_proven("some-deals")
    assert picker.decide("9", "tcg-investments-ebay-tracker", "TCG INVESTMENTS HUB")[0] is False
    picker._stats["tcg-investments-ebay-tracker"] = (18, 6)
    assert not picker.is_proven("tcg-investments-ebay-tracker")

"""Radar products in stock, urgent alerts, quantity guidance, real profit by channel, raffle closing reminders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import Deal, LedgerEntry, Raffle
from app.services.product_memory import ProductMemory
from app.services.quantity import buy_quantity
from app.services.raffles import raffle_alert_text
from app.services.worker import HOT_REASONS

RUNTIME = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=15.0)


def _embed(title, url, price):
    return f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £{price}"


def _lead(text, channel="argos-online"):
    return SimpleNamespace(unified_text=text, urls=[], guild_name="G", channel_name=channel, channel_id="1")


def _radar(app, **kw):
    fields = dict(id="rad-1", title="Pokémon 30th Celebration Ultra Premium Collection", retailer="Argos",
                  retail_price_gbp=169.99, est_resale_low_gbp=290.0, est_resale_high_gbp=340.0, est_profit_gbp=78.0,
                  hype="high", recommendation="enter", source="radar", status="open", valuation_state="valued",
                  verdict_note="Sells out on release.\nLimited print run.")
    fields.update(kw)
    with app.state.session_factory() as db:
        db.add(Raffle(**fields))
        db.commit()


# ---------------------------------------------------------------- release-radar products in stock

def test_radar_product_in_stock_at_retail_becomes_a_deal_without_ai(app):
    _radar(app)
    memory = ProductMemory(app.state.session_factory)
    post = _embed("Pokemon TCG 30th Celebration Ultra Premium Collection Day", "https://www.argos.co.uk/product/55", "169.99")
    assert memory.knows(post)
    result = memory.handle(_lead(post), RUNTIME)
    deal = result.deal
    assert result.action == "deal" and deal.qualified and deal.stock_urgency == "Hot list"
    assert deal.avg_sold_price_gbp == 290.0 and deal.price_basis == "ai_estimate" and deal.retailer == "Argos"
    assert "release radar" in deal.price_basis_note and memory.stats["radar_in_stock"] == 1
    # the same post again is now a known winner at the same shop and price: no second card
    assert memory.handle(_lead(post), RUNTIME).action == "skip"


def test_radar_product_above_retail_or_skipped_is_not_a_deal(app):
    _radar(app)
    _radar(app, id="rad-2", title="LEGO Icons Retired Castle 10305", recommendation="skip")
    memory = ProductMemory(app.state.session_factory)
    scalped = _embed("Pokemon 30th Celebration Ultra Premium Collection", "https://www.shop.co.uk/p/1", "260.00")
    assert memory.handle(_lead(scalped), RUNTIME).action == "skip"
    assert not memory.knows(_embed("LEGO Icons Retired Castle 10305", "https://www.lego.com/p/1", "300"))
    assert not memory.knows(_embed("Pokemon 30th Celebration Binder Collection", "https://www.argos.co.uk/p/2", "30"))


# ---------------------------------------------------------------- urgent alerts

@pytest.mark.asyncio
async def test_urgent_alert_has_top_priority_and_the_shop_on_a_button(test_settings):
    from app.services.notifier import _send_ntfy

    sent = {}

    class Client:
        async def post(self, url, content, headers):
            sent.update(headers)
            return SimpleNamespace(status_code=200, text="")

    deal = Deal(id="u1", title="Prismatic ETB", retailer="Argos", buy_url="https://www.argos.co.uk/p/1",
                buy_price_gbp=49.99, avg_sold_price_gbp=110, net_profit_gbp=41.2, net_roi_pct=82.4,
                stock_urgency="Restock")
    settings = test_settings.model_copy(update={"ntfy_base_url": "https://ntfy.example", "ntfy_topic": "t"})
    assert await _send_ntfy(Client(), deal, "https://x/reports/u1", settings, alert_reason=HOT_REASONS["Restock"], topic="t")
    assert sent["Priority"] == "5" and sent["Click"] == "https://x/reports/u1" and "view, Buy, https://www.argos.co.uk/p/1" in sent["Actions"]
    assert "back in stock" in sent["Title"] and "49.99" in sent["Title"]
    deal.stock_urgency = "Price Drop"
    await _send_ntfy(Client(), deal, "https://x/reports/u1", settings, topic="t")
    assert sent["Priority"] == "3" and sent["Click"] == "https://x/reports/u1"


# ---------------------------------------------------------------- how many to buy

def test_buy_quantity():
    d = SimpleNamespace(qualified=True, sold_90d_count=260, active_listings_count=40, price_basis="verified")
    assert buy_quantity(d)["qty"] == 5 and buy_quantity(d)["weekly"] == 20.0
    d.active_listings_count = 400
    assert buy_quantity(d)["qty"] == 1 and "crowded" in buy_quantity(d)["note"]
    d.active_listings_count, d.price_basis = 40, "ai_estimate"
    assert buy_quantity(d)["qty"] == 2
    d.sold_90d_count = None
    assert buy_quantity(d) is None
    assert buy_quantity(SimpleNamespace(qualified=False, sold_90d_count=260, active_listings_count=1)) is None


def test_card_shows_quantity(client, app):
    with app.state.session_factory() as db:
        db.add(Deal(id="q1", guild_name="G", channel_name="online-flips", channel_id="1", raw_text="x",
                    title="LEGO Qty Set 44444", retailer="Argos", buy_url="https://www.argos.co.uk/p/1",
                    buy_price_gbp=40, avg_sold_price_gbp=100, fee_amount_gbp=13, net_profit_gbp=42.5, net_roi_pct=106,
                    qualified=True, sold_90d_count=260, active_listings_count=40, price_basis="verified"))
        db.commit()
    assert "Suggested: buy up to" in client.get("/").text


# ---------------------------------------------------------------- what you actually made

def test_ledger_shows_real_profit_by_channel(client, app):
    with app.state.session_factory() as db:
        db.add(Deal(id="l1", guild_name="G", channel_name="pokemon-aio-scraper", channel_id="1", raw_text="x",
                    title="ETB", retailer="Argos", buy_url="https://www.argos.co.uk/p/1", buy_price_gbp=50,
                    avg_sold_price_gbp=110, fee_amount_gbp=14, net_profit_gbp=41, net_roi_pct=82, qualified=True))
        now = datetime.now(timezone.utc)
        db.add(LedgerEntry(user_id=1, deal_id="l1", title="ETB", quantity_bought=2, actual_buy_gbp=50.0,
                           actual_sell_gbp=105.0, sold_at=now, realized_profit_gbp=72.0, bought_at=now))
        db.commit()
    page = client.get("/ledger").text
    assert 'id="profit-by-channel"' in page and "pokemon-aio-scraper" in page and "£72.00" in page and "72.0%" in page


# ---------------------------------------------------------------- raffles closing soon

@pytest.mark.asyncio
async def test_raffle_closing_reminder_goes_once(app):
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        db.add_all([
            Raffle(id="r-soon", title="Pokemon Centre UPC raffle", retailer="Pokemon Center", source="discord",
                   status="open", closes_at=now + timedelta(hours=5), est_profit_gbp=80.0, recommendation="enter",
                   retail_price_gbp=120.0, est_resale_low_gbp=230.0, est_resale_high_gbp=260.0),
            Raffle(id="r-later", title="Later raffle", source="discord", status="open",
                   closes_at=now + timedelta(days=4), est_profit_gbp=80.0, recommendation="enter"),
            Raffle(id="r-skip", title="Skip raffle", source="discord", status="open",
                   closes_at=now + timedelta(hours=5), est_profit_gbp=80.0, recommendation="skip"),
        ])
        db.commit()
    scanner, calls = app.state.worker_pool.raffle_scanner, []

    async def notify(raffle, kind=""):
        calls.append((raffle.id, kind == "closing", raffle_alert_text(raffle, kind=kind)[0]))
        return True

    scanner.notify = notify
    assert await scanner.remind_closing() == 1 and await scanner.remind_closing() == 0
    assert calls[0][:2] == ("r-soon", True) and calls[0][2].startswith("⏰ Closes")


@pytest.mark.asyncio
async def test_raffle_closing_reminder_includes_radar_and_unpriced_enter_draws(app):
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        db.add_all([
            Raffle(id="r-radar-enter", title="EQL Topps Merlin Draw", retailer="EQL", source="radar",
                   status="open", closes_at=now + timedelta(hours=3), est_profit_gbp=65.0, recommendation="enter"),
            Raffle(id="r-unpriced-enter", title="New Hyped EQL Drop", retailer="EQL", source="discord",
                   status="open", closes_at=now + timedelta(hours=4), est_profit_gbp=None, recommendation="enter"),
            Raffle(id="r-radar-restock", title="Sold Out Radar Restock", retailer="Topps", source="radar",
                   status="open", closes_at=now + timedelta(hours=3), est_profit_gbp=50.0, recommendation="restock"),
        ])
        db.commit()
    scanner, calls = app.state.worker_pool.raffle_scanner, []

    async def notify(raffle, kind=""):
        calls.append((raffle.id, kind))
        return True

    scanner.notify = notify
    assert await scanner.remind_closing() == 2
    assert {cid for cid, _ in calls} == {"r-radar-enter", "r-unpriced-enter"}


# ---------------------------------------------------------------- pre-orders

@pytest.mark.asyncio
async def test_preorder_list_and_one_alert(client, app):
    radar = app.state.release_radar
    future = (datetime.now(timezone.utc) + timedelta(days=40)).date().isoformat()
    soon = (datetime.now(timezone.utc) + timedelta(days=5)).date().isoformat()
    calls = []

    async def notify(raffle, kind=""):
        calls.append((raffle.title, kind, raffle_alert_text(raffle, kind=kind)[0]))
        return True

    app.state.worker_pool.raffle_scanner.notify = notify
    payload = {"releases": [
        {"title": "Pokemon Mega Charizard Ultra Premium Collection", "product_type": "UPC", "game": "Pokemon",
         "release_date": future, "retailer": "Smyths", "buy_url": "https://www.smythstoys.com/p/1",
         "preorders_open": "open now", "rrp_gbp": 120, "est_resale_low_gbp": 220, "est_resale_high_gbp": 260, "hype": "high"},
        {"title": "LEGO Icons Future Set 10999", "product_type": "Set", "game": "LEGO", "release_date": future,
         "retailer": "LEGO", "buy_url": "https://www.lego.com/p/2", "preorders_open": soon, "rrp_gbp": 200,
         "est_resale_low_gbp": 330, "est_resale_high_gbp": 380, "hype": "high"},
    ]}
    await radar.import_items(payload)
    pre = [c for c in calls if c[1] == "preorder"]
    assert len(pre) == 1 and pre[0][0].startswith("Pokemon Mega Charizard") and pre[0][2].startswith("🛒 Pre-order open")
    await radar.import_items(payload)  # the next run does not push it again
    assert len([c for c in calls if c[1] == "preorder"]) == 1
    page = client.get("/raffles").text
    section = page.split('id="preorders"')[1].split("</section>")[0]
    assert "Pokemon Mega Charizard Ultra Premium Collection" in section and "Pre-order ↗" in section
    assert f"{datetime.fromisoformat(soon):%-d %b} LEGO Icons Future Set 10999 (£200)" in section


# ---------------------------------------------------------------- cashback counts in the profit

def test_cashback_raises_profit_and_roi_and_can_qualify():
    from app.services.research import calculate_uk_roi

    args = dict(buy_price_gbp=100.0, avg_sold_price_gbp=137.0, fee_pct=13.0, shipping_gbp=4.5, min_roi_pct=15.0,
                min_net_profit_gbp=15.0)
    plain = calculate_uk_roi(**args)
    assert plain.net_profit_gbp == 14.69 and not plain.qualified and plain.cashback_gbp == 0
    with_cb = calculate_uk_roi(**args, cashback_pct=5.0)
    assert with_cb.cashback_gbp == 5.0 and with_cb.net_profit_gbp == 19.69 and with_cb.qualified
    assert with_cb.net_roi_pct == round(19.69 / 95 * 100, 1)


def test_worker_deal_carries_the_users_cashback(app):
    from app.services.product_memory import ProductMemory

    with app.state.session_factory() as db:
        d = Deal(id="cb-1", guild_name="G", channel_name="online-flips", channel_id="1",
                 raw_text=_embed("Prismatic Evolutions Elite Trainer Box", "https://www.argos.co.uk/p/1", "49.99"),
                 title="Prismatic Evolutions Elite Trainer Box", retailer="Argos", buy_url="https://www.argos.co.uk/p/1",
                 buy_price_gbp=49.99, avg_sold_price_gbp=110, fee_amount_gbp=14.3, net_profit_gbp=41.2, net_roi_pct=82,
                 qualified=True, ingested_at=datetime.now(timezone.utc) - timedelta(hours=30))
        db.add(d)
        db.commit()
    runtime = SimpleNamespace(**vars(RUNTIME), default_cashback_pct=4.0)
    post = _embed("Prismatic Evolutions Elite Trainer Box", "https://www.argos.co.uk/p/1", "50.00")
    deal = ProductMemory(app.state.session_factory).handle(_lead(post), runtime).deal
    assert deal.cashback_gbp == 2.0 and deal.net_profit_gbp == round(110 - 50 + 2 - 14.3 - 4.5, 2)

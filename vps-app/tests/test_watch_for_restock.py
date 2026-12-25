"""The user, 25 Dec: "change sold out releases to say Watch for restock - also i want it to send notifications to my watch"."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import DeviceToken, Raffle, User
from app.services import notifier
from app.services.raffles import raffle_alert_text, sold_out_now

DUSK = ["Demand: UK pre-orders began 11 Dec and small batches went within minutes. SOLD OUT at The Game Collection on 25 Dec. This is a restock watch, not something to buy today.",
        "Price: £149.99 at most shops."]


@pytest.fixture()
def app(test_settings):
    return create_app(test_settings)


def release(**more):
    return {"title": "The Duskbloods - Collector's Edition (Switch 2)", "release_date": (datetime.now(timezone.utc) + timedelta(days=60)).date().isoformat(),
            "retailer": "The Game Collection", "buy_url": "https://www.thegamecollection.net/dusk", "rrp_gbp": 150, "est_resale_low_gbp": 260,
            "est_resale_high_gbp": 300, "hype": "medium", "preorders_open": "open now", "reasons": DUSK, **more}


def take_in(app, monkeypatch, **more):
    async def no_asks(title):
        return None, []

    told = []

    async def notify(raffle, kind=""):
        told.append((kind, raffle_alert_text(raffle, kind=kind)[0]))
        return True

    monkeypatch.setattr("app.services.release_radar.fetch_ebay_uk_active_asks", no_asks)
    app.state.raffle_scanner.notify = notify
    asyncio.run(app.state.release_radar.import_items({"releases": [release(**more)]}))
    with app.state.session_factory() as db:
        return db.query(Raffle).one(), told


@pytest.mark.parametrize("said, sold_out", [
    (DUSK[0], True), ("SOLD OUT at every UK shop checked on 25 Dec", True), ("Sold out everywhere.", True), ("Out of stock at all UK retailers", True),
    ("Demand: pre-orders sold out almost instantaneously across major UK retailers", False), ("one UK card shop lists £775 (marked sold out on 25 Dec)", False),
    ("It is not sold out everywhere: Smyths has it", False), ("", False)])
def test_only_sold_out_everywhere_now_counts(said, sold_out):
    assert sold_out_now({"reasons": [said]}) is sold_out and sold_out_now({"reasons": said}) is sold_out


def test_the_researchs_own_field_wins():
    assert sold_out_now({"availability": "Sold out", "reasons": []}) and not sold_out_now({"availability": "in stock", "reasons": DUSK})
    assert sold_out_now({"availability": "unknown", "reasons": DUSK})


def test_a_sold_out_release_says_watch_for_restock(app, monkeypatch):
    row, told = take_in(app, monkeypatch)
    assert row.recommendation == "restock" and row.verdict_note.startswith("Sold out at UK shops for now. Profit if you catch a restock: about £")
    assert [kind for kind, _ in told] == [""] and "Upcoming — Watch for restock: The Duskbloods" in told[0][1]  # and no "Pre-order open" alert
    page = TestClient(app).get("/raffles").text
    assert "🔔 Watch for restock" in page and "✅ Buy" not in page and "Check for stock ↗" in page and "data-preorder=" not in page


def test_back_in_stock_is_told_once(app, monkeypatch):
    with app.state.session_factory() as db:  # told of the pre-order before it sold out
        take_in(app, monkeypatch, reasons=["In demand"])
        assert db.query(Raffle).one().preorder_alert_at
    assert take_in(app, monkeypatch)[1] == []
    row, told = take_in(app, monkeypatch, availability="in stock")
    assert row.recommendation == "enter" and [kind for kind, _ in told] == ["preorder"] and "Buy" in told[0][1]
    assert take_in(app, monkeypatch, availability="in stock")[1] == []


def test_a_likely_loss_stays_a_skip_and_a_draw_you_can_enter_stays_open(app, monkeypatch):
    assert take_in(app, monkeypatch, est_resale_low_gbp=120, est_resale_high_gbp=130)[0].recommendation == "skip"


def test_those_already_stored_are_put_right(app):
    with app.state.session_factory() as db:
        for i, source, why in (("a", "radar", DUSK[0]), ("b", "radar", "Pre-orders sold out in minutes"), ("c", "web", DUSK[0])):
            db.add(Raffle(id=i, dedup_hash=i, title=i, source=source, recommendation="enter", verdict_note=f"Profit if won: about £31 after fees.\n{why}"))
        db.commit()
    scanner = app.state.raffle_scanner
    assert scanner.recheck_sold_out() == 1 and scanner.recheck_sold_out() == 0
    with app.state.session_factory() as db:
        assert [db.get(Raffle, i).recommendation for i in "abc"] == ["restock", "enter", "enter"]
        assert db.get(Raffle, "a").verdict_note == f"Sold out at UK shops for now. Profit if you catch a restock: about £31 after fees.\n{DUSK[0]}"


def test_every_push_can_go_on_to_a_watch(app, monkeypatch):
    from firebase_admin import messaging

    sent = []
    monkeypatch.setattr(notifier, "_ensure_firebase_app", lambda path: object())
    monkeypatch.setattr(messaging, "send", lambda msg, app=None: sent.append(msg))
    settings, sessions = app.state.settings.model_copy(update={"ntfy_base_url": ""}), app.state.session_factory
    with sessions() as db:
        user = db.query(User).filter(User.is_admin.is_(True)).first().id
        db.add(DeviceToken(token="t" * 40, user_id=user))
        db.commit()
    asyncio.run(notifier.send_user_alert(settings, sessions, user_id=user, topic="", title="🔭 Upcoming", body="b", click_url="https://deals.kashjelly.vip/raffles"))
    asyncio.run(notifier.send_test_fcm(settings, sessions, user_id=user))
    assert len(sent) == 2
    for msg in sent:
        how = messaging._MessagingService.encode_message(msg)["android"]
        assert how["priority"] == "high" and "collapse_key" not in how
        assert how["notification"]["channel_id"] == "resell_deals_high" and how["notification"]["visibility"] == "PUBLIC"
        assert not how["notification"].get("local_only")  # "local only" is what keeps an alert off a watch

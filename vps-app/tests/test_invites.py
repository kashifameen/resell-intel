"""24 Dec 2026, phase 3 of the v2 upgrades: Amazon UK's invite-only drops and Nintendo's pre-orders must not be lost on the way in."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import Raffle
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services.channel_picker import score_channel
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import normalize_ingest_payload
from app.services.prefilter import is_hype, is_hyped_offer, no_margin_at_rrp
from app.services.raffles import invite_lead, is_invite_text, raffle_alert_text, raffle_lead
from test_hobby_boxes import launch, sale  # noqa: F401  (the fixture that lets the worker price a draw)

AMAZON = "https://www.amazon.co.uk/dp/B0DXYZ1234"
BOX = "Pokemon TCG: Prismatic Evolutions Super Premium Collection"


def post(title, url=AMAZON, about="", channel="amazon-uk", **fields):
    return IngestPayload(guild_name="G", channel_name=channel, channel_id="9", message_id="1", timestamp="", embeds=[EmbedPayload(
        title=title, url=url, description=about, image_url="", fields=[EmbedFieldPayload(name=k, value=v) for k, v in fields.items()])])


@pytest.mark.parametrize("text", ["Request an invitation", "Request invite", "Status: Invite Only", "Invitation-only", "Available by invitation", "Amazon have opened invites for this",
                                  "Invites are now open", "Register your interest", "Request your invite here"])
def test_the_words_of_an_invitation(text):
    assert is_invite_text(text)


@pytest.mark.parametrize("text", ["We are an invite-only cook group", "Invite only Discord", "Invite 3 friends to win", "discord invite link", "In stock now", "Interest free credit", "inviting colours"])
def test_words_that_are_no_invitation_to_buy(text):
    assert not is_invite_text(text)


@pytest.mark.parametrize("payload", [
    post(BOX, about="Request an invitation", Price="£79.99"),
    post(BOX, about="This item is available by invitation"),  # no price given
    post(BOX, Price="N/A", Type="Invite Only"),
    post("Nintendo Switch 2 Console", "https://store.nintendo.co.uk/en/switch-2", "Register your interest", Price="£395.99"),
    post("The Legend of Zelda Collector’s Edition", "https://store.nintendo.co.uk/en/zelda-000001", "Invitations open", Price="£99.99"),
    IngestPayload(guild_name="G", channel_name="amazon-invites", channel_id="9", message_id="1", timestamp="",
                  content=f"Amazon UK opened invites for the {BOX}, request your invite here https://amzn.to/3abcXYZ"),
])
def test_a_hyped_invitation_is_handled_as_a_draw(payload):
    lead = raffle_lead(payload) or invite_lead(payload)
    assert lead is not None and lead.kind == "raffle" and lead.by_invitation


@pytest.mark.parametrize("payload", [
    post("Breville Impressions Kettle", about="Request an invitation", Price="£29.99"),  # not hyped: an ordinary post
    post(BOX, "https://vip-cards.example/p/1", "Invite only", Price="£79.99"),  # a shop nobody knows
    post(BOX, about="Used - Very Good. Request an invitation", Price="£79.99", Condition="Used"),
    post("Pikachu ex 238/191 PSA 10 Pokemon card", about="Request an invitation", Price="£79.99"),
    post("Nike Air Jordan 1 Limited Edition trainers", about="Request an invitation", Price="£179.99"),
    post(BOX, Price="£79.99"),  # simply on sale
])
def test_what_stays_an_ordinary_post_or_out(payload):
    assert invite_lead(payload) is None


def test_channels_about_invitations_and_pre_orders_are_read():
    for name in ("amazon-invites", "amazon-invite-only", "invite-only", "pokemon-invites", "nintendo-store-uk", "pre-orders", "collectors-editions"):
        assert score_channel(name)[0], name
    for name in ("invites", "server-invites", "pokemon-invites-chat", "sneaker-invites"):
        assert not score_channel(name)[0], name


def test_nintendos_pre_orders_pass_the_free_checks():
    runtime = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_net_profit_gbp=30.0, min_roi_pct=25.0)
    for title in ("Metroid Prime 4: Beyond + Steelbook", "The Legend of Zelda: Ocarina of Time Collector’s Edition", "Splatoon Raiders amiibo"):
        payload = post(title, "https://store.nintendo.co.uk/en/a-000001", "Pre-order, charged on dispatch", "restock-monitor", Price="£59.99")
        lead, why = normalize_ingest_payload(payload)
        found = read_monitor_post(lead.unified_text, lead.urls)
        assert why is None and raffle_lead(payload) is None and not no_margin_at_rrp(lead.unified_text, lead.urls, runtime, "restock-monitor")
        assert is_hyped_offer(found.title, found.product_url, lead.unified_text)
    assert is_hype("Zelda Collector’s Edition") and not is_hyped_offer("Super Mario T-Shirt", "https://store.nintendo.co.uk/en/shirt", "In stock")
    assert not is_hyped_offer("Kettle", AMAZON, "pre-order")


def test_an_invitation_is_priced_on_ebay_and_alerted_once(app, launch):  # noqa: F811
    sales = [sale(p, f"{BOX} Sealed UK", n) for n, p in enumerate((165, 170, 172, 168), 1)]
    alerts, raffle_alerts, engine = launch(sales, post(BOX, about="Request an invitation", Price="£79.99"))
    deal, = alerts
    assert launch.answer["reason"] == "raffle" and raffle_alerts == [] and engine.asked == 0  # one alert, no AI
    assert "By invitation" in deal.price_signal and "only if you are chosen" in deal.price_signal and deal.buy_url == AMAZON and deal.qualified
    with app.state.session_factory() as db:
        assert db.execute(select(Raffle)).scalar_one().recommendation == "enter"
    assert "Ask for an invitation" in TestClient(app).get("/raffles").text


def test_an_invitation_with_no_sales_yet_is_judged_like_a_launch(launch):  # noqa: F811
    alerts, raffle_alerts, engine = launch([], post(BOX, about="Request an invitation", Price="£279.99"))
    title, = raffle_alerts
    assert alerts == [] and engine.asked == 1 and title.startswith("🎟️ Invite-only")
    body = raffle_alert_text(Raffle(title=BOX, retailer="Amazon UK", raw_text="Request an invitation", retail_price_gbp=79.99, est_profit_gbp=40, est_resale_low_gbp=150))[1]
    assert body.startswith("Amazon UK: ask for an invitation") and "Retail £79.99" in body
    assert raffle_alert_text(Raffle(title=BOX, retailer="Smyths", raw_text="Raffle", retail_price_gbp=79.99, est_profit_gbp=40))[1].startswith("Smyths raffle, retail £79.99")

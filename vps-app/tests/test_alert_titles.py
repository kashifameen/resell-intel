"""A title that ends in a blank is refused by the web client itself, so the alert never left (25 Dec)."""

import asyncio
from datetime import datetime, timezone

import h11
import httpx
import pytest

from app.models import Deal
from app.services import notifier

KINDLE = 'Amazon Kindle Paperwhite Signature Edition 32GB 12th Gen 7" Black New Sealed'
CODEX = "The Horus Heresy: The End and the Death Volume II Collector's Special Limited Edition"
TITLES = [KINDLE, CODEX, "Pokemon Scarlet and Violet Elite Trainer Box ™", "🎟️ Labubu Big Into Energy 🎉", "Kill Team:\r\nHivestorm\x07 \t", "Short Title"]


@pytest.fixture()
def phone(app):
    """An ntfy server that is as strict about headers as the real connection is; httpx's own stand-in checks nothing."""
    got = []

    def answer(request):
        try:
            h11.Request(method=request.method, target=request.url.raw_path, headers=request.headers.raw)
        except h11.LocalProtocolError as exc:
            raise httpx.LocalProtocolError(str(exc), request=request) from exc
        got.append(request.headers["title"])
        return httpx.Response(200)

    app.state.settings.ntfy_base_url, app.state.settings.ntfy_topic = "https://ntfy.example", "a-topic-of-a-test-1234"
    app.state.settings.telegram_bot_token = app.state.settings.discord_webhook_url = ""
    return got, httpx.AsyncClient(transport=httpx.MockTransport(answer))


@pytest.mark.parametrize("title", TITLES, ids=range(len(TITLES)))
def test_an_alert_arrives_wherever_its_title_is_cut(app, phone, title):
    got, client = phone
    deal = Deal(id="abc", title=title, buy_url="https://www.argos.co.uk/product/1234567", retailer="Argos", channel_name="deals", buy_price_gbp=100.0,
                ingested_at=datetime.now(timezone.utc), qualified=True, category="other", raw_text="x", avg_sold_price_gbp=200, net_profit_gbp=60,
                net_roi_pct=60, fee_amount_gbp=5, stock_urgency="Restock")
    settings, sessions = app.state.settings, app.state.session_factory
    assert asyncio.run(notifier._send_ntfy(client, deal, "https://deals.example/d", settings))
    for cut in (70, 200):
        said = f"Opens on Saturday: {title[:cut]}"
        assert asyncio.run(notifier.send_user_alert(settings, sessions, user_id=1, topic=settings.ntfy_topic, title=said, body="x",
                                                    click_url="https://shop.example/", http_client=client))
        assert asyncio.run(notifier.send_admin_alert(settings, sessions, title=said, body="x", http_client=client))
    assert len(got) == 5 and all(t == " ".join(t.split()) for t in got) and got[1].startswith("Opens on Saturday: ")


def test_a_title_keeps_its_words():
    assert notifier._header_title(f"HIGH PRIORITY: +£60 - {KINDLE}", 200) == f"HIGH PRIORITY: +GBP 60 - {KINDLE}"
    assert notifier._header_title("Pop Mart™ Labubu", 9) == "Pop Mart"

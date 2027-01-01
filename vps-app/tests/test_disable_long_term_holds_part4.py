"""Part 4 (1 Jan 2027): Switch off Long-Term Holds by default without touching Holdings or retiring LEGO fast-pass."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from app.config import Settings
from app.services.fast_pass import fast_pass_reason
from app.services.watchlist import WatchHit
from test_past_alerts import ALOY, checked, me, phone  # noqa: F401


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_long_term_holds_is_off_by_default_while_retiring_lego_stays_on():
    settings = Settings(_env_file=None)
    assert settings.long_term_holds_enabled is False
    assert settings.retiring_lego_enabled is True


def test_old_holds_urls_redirect_to_feed_when_off(app, client):
    assert app.state.settings.long_term_holds_enabled is False

    r_index = client.get("/holds", follow_redirects=False)
    assert r_index.status_code == 302
    assert r_index.headers["location"] == "/"

    r_item = client.get("/holds/77037", follow_redirects=False)
    assert r_item.status_code == 302
    assert r_item.headers["location"] == "/"


def test_no_menu_tab_help_or_report_block_when_off(app, client):
    assert app.state.settings.long_term_holds_enabled is False

    # Feed page: no nav item, no More drawer item, no feed tab, no welcome guide help text
    feed_html = client.get("/").text
    assert 'href="/holds"' not in feed_html
    assert "Long-term holds" not in feed_html
    assert "Long-term<span" not in feed_html

    # Seed a retiring LEGO set and a deal for it: report page must NOT show the hold block
    seen = datetime.now(timezone.utc).isoformat()
    app.state.retiring_lego._remember([{"number": "77037", "title": ALOY, "rrp": 39.99}], True, seen)
    checked(
        app,
        "lego-retiring-off",
        title=ALOY,
        buy_price_gbp=23.99,
        avg_sold_price_gbp=25.77,
        value_market_gbp=25.77,
        value_low_gbp=24.0,
        qualified=False,
    )
    report_html = client.get("/reports/lego-retiring-off").text
    assert "As a long-term hold" not in report_html
    assert 'href="/holds/' not in report_html


def test_no_long_term_hold_alerts_when_off(app, phone):  # noqa: F811
    assert app.state.settings.long_term_holds_enabled is False

    retiring_hit = WatchHit(
        item_id=1,
        user_id=me(app),
        term="77037",
        target_price_gbp=27.99,
        title=ALOY,
        price_gbp=23.99,
        was_price_gbp=39.99,
        url="https://www.smythstoys.com/uk/en-gb/p/77037",
        shop="Smyths Toys",
        channel_name="lego-deals",
        source="retiring",
        rrp_gbp=39.99,
        product_key="lego:77037",
    )
    assert asyncio.run(app.state.watchlist.send(retiring_hit)) is False
    assert asyncio.run(app.state.watchlist.send_all([retiring_hit], "Smyths Toys")) == []
    assert phone.got == []


def test_holdings_page_is_untouched_and_retiring_lego_feeds_fast_pass(app, client):
    assert app.state.settings.long_term_holds_enabled is False

    # Holdings (/holdings) is the owner's own stock and must remain fully accessible
    r = client.get("/holdings", follow_redirects=False)
    assert r.status_code == 200
    assert "Holdings" in r.text

    # Retiring LEGO list is still kept for services/fast_pass.py so profitable sets arrive as normal deals
    seen = datetime.now(timezone.utc).isoformat()
    app.state.retiring_lego._remember([{"number": "77037", "title": ALOY, "rrp": 39.99}], True, seen)
    retiring_sets = set(app.state.retiring_lego.state["known"].keys())
    reason = fast_pass_reason(
        ALOY,
        buy_price=23.99,  # 40% off £39.99 RRP
        was_price=39.99,
        retiring_lego_sets=retiring_sets,
    )
    assert reason
    assert "retiring" in reason.lower()


def test_handoff_and_agents_document_long_term_holds_switched_off():
    handoff = (REPO_ROOT / "HANDOFF.md").read_text(encoding="utf-8")
    agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "Long-Term Holds" in handoff and "not be developed further" in handoff
    assert "Long-Term Holds" in agents and "not to be developed further" in agents

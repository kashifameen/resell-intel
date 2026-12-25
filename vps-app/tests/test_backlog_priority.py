"""Claude's valuation slots go to things that flip: junk stays out, brands and proven channels first."""

from __future__ import annotations

import pytest

from app.schemas import NormalizedLead
from app.services.claude_backlog import is_backlog_junk, lead_priority


def _lead(n: int, text: str, channel: str = "50-70-discount") -> NormalizedLead:
    return NormalizedLead(
        guild_name="G", channel_name=channel, channel_id="c1", timestamp="2026-12-17T12:00:00+00:00",
        unified_text=text, urls=[f"https://www.amazon.co.uk/dp/B{n:09d}"], canonical_url=f"https://www.amazon.co.uk/dp/B{n:09d}",
        dedup_hash=f"prio-{n}", item_fingerprint=f"fpp-{n}", image_urls=[],
    )


@pytest.mark.parametrize("text,junk", [
    ("A CAUSE D UN ASSASSINAT - BLU-RAY £17.80", True),
    ("Harry Potter paperback £5", True),
    ("Harry Potter paperback box set £25", False),  # a box set of books is not any paperback (resell lanes, 24 Dec)
    ("Vitamin D3 capsules 365 pack £12", True),
    ("Dune Part Two 4K Blu-ray Steelbook limited edition £30", False),
    ("LEGO 75375 Millennium Falcon £59.99", False),
    ("Ninja Creami ice cream maker £99", False),
    ("Ninja Foodi air fryer £99", True),  # bulky: small postable items only
])
def test_junk(text, junk):
    assert is_backlog_junk(text) is junk


def test_priority_order():
    assert lead_priority("online-flips", "Ninja air fryer 60% off", 99, proven=True) == 7
    assert lead_priority("50-70-discount", "Dyson V8 Discount: 55.0%", 149) == 4
    assert lead_priority("50-70-discount", "Unbranded garden hose", 12) == 0


def test_junk_not_queued_and_brands_first(app):
    backlog = app.state.claude_backlog
    assert not backlog.offer(_lead(1, "Title: Some film BLU-RAY\nCurrent Price: £17.80"), buy_price=17.8,
                             query="Some film BLU-RAY", est_profit=None)
    assert backlog.status()["junk_skipped"] == 1
    assert backlog.offer(_lead(2, "Title: Garden hose 30m\nCurrent Price: £14"), buy_price=14, query="Garden hose",
                         est_profit=None)
    assert backlog.offer(_lead(3, "Title: Dyson V8 Absolute\nCurrent Price: £149\nDiscount: 55.0%"), buy_price=149,
                         query="Dyson V8 Absolute", est_profit=None)
    backlog.is_proven = lambda name: name == "online-flips"
    assert backlog.offer(_lead(4, "Title: Ninja grill\nCurrent Price: £60", channel="online-flips"), buy_price=60,
                         query="Ninja grill", est_profit=None)
    order = [p["search_query"] for p in backlog.pending(10)]
    assert order == ["Ninja grill", "Dyson V8 Absolute", "Garden hose"]

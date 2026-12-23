"""Argos prices posted with the code already taken off (the £63.70 throw that cost £91 on the page)."""

from types import SimpleNamespace

import pytest

from app.models import Deal
from app.services.code_price import code_note, price_without_code
from app.services.notifier import build_deal_alert

ARGOS = "https://www.argos.co.uk/product/9522204"


@pytest.mark.parametrize("price,shelf", [
    (63.70, (91.0, 30)), (48.30, (69.0, 30)), (34.30, (49.0, 30)), (27.30, (39.0, 30)),  # real posts, 23 Dec
    (107.99, None), (20.0, None), (62.5, None), (74.49, None), (0, None), (None, None)])
def test_the_price_without_the_code_is_worked_out_only_when_certain(price, shelf):
    assert price_without_code(price) == shelf


def test_only_argos_deals_get_the_note():
    assert "£91.00" in code_note(SimpleNamespace(buy_url=ARGOS, buy_price_gbp=63.7))
    assert "may need a discount code" in code_note(SimpleNamespace(buy_url=ARGOS, buy_price_gbp=60.0))
    for url in ("https://www.currys.co.uk/x", "https://argos.co.uk.evil.com/x", "", None):
        assert code_note(SimpleNamespace(buy_url=url, buy_price_gbp=63.7)) == ""


def test_the_card_report_and_alert_all_say_so(app, client):
    with app.state.session_factory() as db:
        deal = Deal(title="Dreamland Husky Heated Throw", category="retail_tech", retailer="Argos", buy_url=ARGOS, qualified=True,
                    buy_price_gbp=63.7, avg_sold_price_gbp=103.99, net_profit_gbp=22.27, net_roi_pct=35, fee_pct_used=0,
                    fee_amount_gbp=0, shipping_gbp=4.5)
        db.add(deal)
        db.commit()
        db.refresh(deal)
        lines = build_deal_alert(deal, "https://x/r").lines
        assert "£91.00" in lines[2]
        assert "£91.00" in client.get("/").text and "£91.00" in client.get(f"/reports/{deal.report_id if hasattr(deal, 'report_id') else deal.id}").text

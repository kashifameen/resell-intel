"""UK Net Payout Matrix, HTMX cashback booster, checkout bar, and best-exit alerts."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.models import Deal
from app.services.notifier import send_deal_notifications
from app.services.payouts import EBAY_BUSINESS, EBAY_PRIVATE, STOCKX, VINTED, FeeConfig, best_exit_summary, compute_payout_matrix


def test_matrix_exact_values():
    m = compute_payout_matrix(50.0, 100.0, FeeConfig(postage_gbp=4.50), stockx_price_gbp=100.0)
    rows = {r.platform: r for r in m.rows}
    assert (rows[EBAY_PRIVATE].fees_gbp, rows[EBAY_PRIVATE].net_profit_gbp, rows[EBAY_PRIVATE].roi_pct) == (0.0, 45.5, 91.0)
    assert (rows[EBAY_BUSINESS].fees_gbp, rows[EBAY_BUSINESS].net_profit_gbp, rows[EBAY_BUSINESS].roi_pct) == (13.45, 32.05, 64.1)
    assert (rows[VINTED].fees_gbp, rows[VINTED].postage_gbp, rows[VINTED].net_profit_gbp, rows[VINTED].roi_pct) == (0.0, 0.0, 50.0, 100.0)
    assert (rows[STOCKX].fees_gbp, rows[STOCKX].postage_gbp, rows[STOCKX].net_profit_gbp, rows[STOCKX].roi_pct) == (12.5, 4.0, 33.5, 67.0)
    assert m.best.platform == VINTED

    boosted = compute_payout_matrix(50.0, 100.0, FeeConfig(), cashback_pct=10)
    assert boosted.cashback_gbp == 5.0 and boosted.effective_cost_gbp == 45.0
    vinted = next(r for r in boosted.rows if r.platform == VINTED)
    assert (vinted.net_profit_gbp, vinted.roi_pct) == (55.0, 122.2)

    custom = compute_payout_matrix(50.0, 100.0, FeeConfig(ebay_business_fee_pct=10.0, stockx_fee_pct=8.0))
    assert next(r for r in custom.rows if r.platform == EBAY_BUSINESS).fees_gbp == 10.65
    assert compute_payout_matrix(10, 0).best is None

    assert best_exit_summary("Vinted UK", 28.5, 63.2) == "Best on Vinted UK: +£28.50 / 63% ROI"


def _seed(client, **overrides) -> str:
    fields = dict(
        id="pay-01", title="Pokemon 151 Ultra Premium Collection", brand="Pokemon", sku="UPC151", retailer="Smyths",
        buy_url="https://www.smythstoys.com/uk/en-gb/p/151", buy_price_gbp=50.0, avg_sold_price_gbp=100.0,
        fee_pct_used=13.0, fee_amount_gbp=13.0, shipping_gbp=4.5, net_profit_gbp=32.5, net_roi_pct=65.0, qualified=True,
        category="trading_cards", best_exit_platform=VINTED, best_exit_net_gbp=50.0, best_exit_roi_pct=100.0,
    )
    fields.update(overrides)
    with client.app.state.session_factory() as db:
        db.add(Deal(**fields))
        db.commit()
    return fields["id"]


def test_report_payout_matrix_htmx_cashback_and_checkout_bar(client):
    deal_id = _seed(client)
    html = client.get(f"/reports/{deal_id}").text
    for platform in (EBAY_PRIVATE, EBAY_BUSINESS, VINTED):
        assert platform in html
    assert STOCKX not in html
    assert 'hx-post="/reports/pay-01/payout"' in html
    assert "Best on Vinted UK: +£50.00 / 100% ROI" in html
    # Speed-to-Checkout bar
    assert "Buy Now ↗" in html and "Copy SKU" in html
    assert "LH_Sold=1" in html and "LH_PrefLoc=1" in html
    assert "vinted.co.uk/catalog?search_text=" in html
    assert "topcashback.co.uk/search/merchants/?s=Smyths" in html
    assert 'data-copy-text="UPC151"' in html

    partial = client.post(f"/reports/{deal_id}/payout", data={"cashback_pct": "10"})
    assert partial.status_code == 200
    assert "<html" not in partial.text and 'id="payout-matrix"' in partial.text
    assert "£55.00" in partial.text and "122.2%" in partial.text
    assert "Effective cost" in partial.text

    # Persisted per user
    assert 'value="10"' in client.get(f"/reports/{deal_id}").text
    assert client.post(f"/reports/{deal_id}/payout", data={"cashback_pct": "abc"}).status_code == 400


@pytest.mark.asyncio
async def test_alerts_include_best_exit_and_fcm_is_non_collapsible(test_settings, tmp_path, monkeypatch):
    import firebase_admin.messaging as messaging

    from app.services import notifier

    sa = tmp_path / "sa.json"
    sa.write_text("{}")
    settings = test_settings.model_copy(update={"firebase_service_account_path": str(sa)})
    deal = Deal(
        id="be1", title="Lego Rivendell", retailer="Argos", buy_url="", buy_price_gbp=300.0, avg_sold_price_gbp=420.0,
        fee_pct_used=13.0, fee_amount_gbp=54.6, shipping_gbp=4.5, net_profit_gbp=60.9, net_roi_pct=20.3, qualified=True,
        category="lego_toys", best_exit_platform="Vinted UK", best_exit_net_gbp=120.0, best_exit_roi_pct=40.0,
        saturation_label="Moderate", vinted_price_gbp=420.0,
    )

    sent_msgs = []
    monkeypatch.setattr(notifier, "_ensure_firebase_app", lambda path: object())
    monkeypatch.setattr(messaging, "send", lambda msg, app=None: sent_msgs.append(msg) or "id")

    class _Session:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, q): return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: ["tok-1"]))

    ntfy_bodies = []

    def handler(request):
        ntfy_bodies.append(request.content.decode())
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        results = await send_deal_notifications(deal, settings, session_factory=lambda: _Session(), http_client=http)

    assert results["fcm"] is True and results["ntfy"] is True
    msg = sent_msgs[0]
    assert msg.android.collapse_key is None and msg.android.priority == "high"
    assert msg.data["best_exit_summary"] == "Best on Vinted UK: +£120.00 / 40% ROI"
    for body in (msg.notification.body, *ntfy_bodies):  # the profit on eBay, as on the card; Vinted beside it, because it has sold there
        assert "Est. profit £60.90 (20% ROI) · sells about £420.00 on eBay UK" in body
    assert "Best on Vinted UK: +£120.00 / 40% ROI" in ntfy_bodies[0]

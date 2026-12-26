"""What happens when a deal's Buy link dies.

If another shop had the same product (the card's "Also at" list), the deal switches to the cheapest of them and its
profit is worked out again at that price, so a winner stays on the feed with a link that works. With no other shop,
the deal is marked gone: it leaves the feed, sits under the "Gone" filter, and comes back if the link checker later
finds it live.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from app.models import Deal
from app.services import page_answer
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.research import calculate_uk_roi
from app.services.safe_web import host_of

# What a move to another shop writes over. Kept in Deal.before_move_json, for Analytics
FIGURES = ("buy_price_gbp", "net_profit_gbp", "net_roi_pct", "best_exit_net_gbp", "best_exit_roi_pct", "cashback_gbp", "qualified",
           "disqualification_reason")
LEFT = "left"  # beside them: the pages it was moved away from, and what each said last (services/long_holds.py)


def _host(url: str) -> str:
    return host_of(url).removeprefix("www.")


def mark_gone(deal: Deal, detail: str, now: datetime | None = None, status: str = "expired") -> None:
    """status 'expired' (link dead) or 'sold' (sold out): either takes the deal off the feed."""
    now = now or datetime.now(timezone.utc)
    page_answer.note(deal, detail[:160], now, gone=True)
    deal.link_status = status if status in ("expired", "sold") else "expired"
    deal.link_status_detail = detail[:160]
    deal.link_checked_at = now
    deal.link_dead_since = deal.link_dead_since or now
    deal.link_dead_strikes = max(deal.link_dead_strikes or 0, 2)


def switch_to_other_shop(deal: Deal, runtime) -> bool:
    """Move the deal to the cheapest other shop on its "Also at" list. False when there is none to move to."""
    dead_host = _host(deal.buy_url)
    options = []
    for item in deal.also_at:
        try:
            price = float(item.get("price_gbp") or 0)
        except (TypeError, ValueError):
            continue
        url = str(item.get("url") or "")
        if price > 0 and url.startswith("https://") and _host(url) != dead_host:
            options.append((price, url, str(item.get("retailer") or "") or _host(url)))
    if not options or not deal.avg_sold_price_gbp:
        return False
    price, url, retailer = min(options)
    from app.services.postage import with_postage

    sized = with_postage(runtime, deal.title, price, deal.category)
    cashback_pct = float(getattr(runtime, "default_cashback_pct", 0.0) or 0.0)
    roi = calculate_uk_roi(
        buy_price_gbp=price, avg_sold_price_gbp=float(deal.avg_sold_price_gbp),
        fee_pct=float(deal.fee_pct_used or runtime.platform_fee_pct),
        shipping_gbp=float(deal.shipping_gbp if deal.shipping_gbp is not None else runtime.default_shipping_gbp),
        min_roi_pct=float(sized.min_roi_pct), min_net_profit_gbp=float(runtime.min_net_profit_gbp),
        cashback_pct=cashback_pct,
    )
    old_shop = deal.retailer or dead_host
    before = json.loads(deal.before_move_json or "{}") or {name: getattr(deal, name) for name in FIGURES}  # a second move keeps the first ones
    before[LEFT] = [*before.get(LEFT, []), {"url": deal.buy_url, "shop": deal.retailer, "price": deal.buy_price_gbp, "answer": page_answer.read(deal) or {"gone": "sold out", "seen_at": datetime.now(timezone.utc).isoformat()}}]
    deal.before_move_json = json.dumps(before)
    deal.buy_url, deal.retailer, deal.buy_price_gbp = url, retailer, roi.buy_price_gbp
    deal.fee_amount_gbp, deal.net_profit_gbp, deal.net_roi_pct = roi.fee_amount_gbp, roi.net_profit_gbp, roi.net_roi_pct
    deal.cashback_gbp, deal.qualified = roi.cashback_gbp, roi.qualified
    deal.disqualification_reason = roi.disqualification_reason
    payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(sized),
                                   cashback_pct=cashback_pct, vinted_price_gbp=deal.vinted_price_gbp)
    best = payout.best
    deal.payout_matrix_json = json.dumps(payout.rows_as_dicts())
    deal.best_exit_platform = best.platform if best else ""
    deal.best_exit_net_gbp = best.net_profit_gbp if best else None
    deal.best_exit_roi_pct = best.roi_pct if best else None
    deal.also_at_json = json.dumps([a for a in deal.also_at if str(a.get("url") or "") != url])
    deal.price_basis_note = (f"{deal.price_basis_note or ''} Link at {old_shop} died; moved to {retailer} "
                             f"at £{price:.2f}.").strip()[:1000]
    deal.link_status, deal.link_status_detail = "unchecked", f"moved from {old_shop}"[:160]
    deal.link_dead_strikes, deal.link_dead_since, deal.link_unknown_streak = 0, None, 0
    deal.link_checked_at, deal.cart_url, deal.page_answer_json = None, "", "{}"  # the new shop's page is not read yet
    return True


def retire(deal: Deal, detail: str, runtime=None, now: datetime | None = None, status: str = "expired") -> str:
    """'moved' when another shop took over, 'gone' when the deal leaves the feed."""
    page_answer.note(deal, detail, now or datetime.now(timezone.utc), gone=True)
    if runtime is not None and switch_to_other_shop(deal, runtime):
        return "moved"
    mark_gone(deal, detail, now, status=status)
    return "gone"

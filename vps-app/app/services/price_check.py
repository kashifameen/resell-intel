"""5-second 'Buy or Pass' quick price check for any product/model + asking price.

Designed for on-the-spot checks (including Facebook Marketplace, Vinted, car boot or
in-store finds) without scraping peer-to-peer sites: the user types a model/title and
asking price, we check real UK sold comps via MarketResearchEngine, compute UK net
payouts + Max Safe Buy Price, and return a clear BUY / WATCH / PASS verdict.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote_plus

from app.schemas import ExtractedLead
from app.services import lego

if TYPE_CHECKING:
    from app.services.research import LeadAnalysis
from app.services.payouts import EBAY_PRIVATE, FeeConfig, compute_payout_matrix
from app.services.postage import with_postage
from app.services.sales_speed import rating as speed_rating, sold_in_30_days
from app.services.valuation import CONFIDENCE_LABELS, LOW, judge

_TRAILING_PRICE_RE = re.compile(r"(?:^|\s)£\s*(\d+(?:\.\d{1,2})?)\s*$")
_COUNTERFEIT_RE = re.compile(
    r"\b(?:milwaukee|m18|m12|makita|dewalt|airpods?|apple\s+watch|dyson|ghd|stanley|pok[eé]mon|labubu|pop\s?mart|jellycat|chanel|dior|creed|tom\s+ford|rolex)\b",
    re.IGNORECASE,
)
_MILWAUKEE_BATTERY_RE = re.compile(
    r"\b(?:milwaukee|m18|m12)\b.*\b(?:battery|batteries|ah|5\.0|8\.0|12\.0|high\s+output|forge|m18b\d|m12b\d)\b",
    re.IGNORECASE,
)


def parse_quick_input(query: str, buy_price_gbp: float | None = None) -> tuple[str, float | None]:
    """Clean a quick-check query and optionally extract a trailing £price if the price box was blank."""
    clean = " ".join((query or "").strip().split())
    price = buy_price_gbp
    if price is None and clean:
        m = _TRAILING_PRICE_RE.search(clean)
        if m:
            price = float(m.group(1))
            clean = clean[:m.start()].strip(" -–—@")
    return clean, price


def max_safe_buy_price(
    sold_gbp: float,
    *,
    target_profit_gbp: float,
    fee_pct: float = 0.0,
    postage_gbp: float = 4.50,
    packaging_gbp: float = 0.0,
) -> float:
    """Maximum buy price that still leaves ``target_profit_gbp`` net after fees, postage and packaging."""
    net_sale = max(float(sold_gbp), 0.0) * (1.0 - max(float(fee_pct), 0.0) / 100.0)
    ceiling = net_sale - max(float(postage_gbp), 0.0) - max(float(packaging_gbp), 0.0) - max(float(target_profit_gbp), 0.0)
    return round(max(ceiling, 0.0), 2)


def counterfeit_warning(title: str, source: str = "retail") -> str:
    """Plain-English counterfeit / condition caution for peer-to-peer or high-fake items."""
    is_p2p = (source or "").lower() in {"marketplace", "p2p", "vinted", "facebook"}
    if _MILWAUKEE_BATTERY_RE.search(title or ""):
        return (
            "High counterfeit risk: fake Milwaukee M18/M12 batteries are widespread on Facebook Marketplace & Vinted. "
            "Check UK dealer receipt, serial/date code, label font, and weight before paying."
        )
    if is_p2p and _COUNTERFEIT_RE.search(title or ""):
        return (
            "Peer-to-peer fake/condition check: verify UK proof of purchase, serial number, and confirm it is "
            "genuine & unused/working before buying (eBay comps below are mostly brand-new/tested sales)."
        )
    if is_p2p:
        return (
            "Facebook Marketplace / Vinted check: confirm item condition, completeness, and collection/postage costs "
            "— eBay UK comps below reflect typical sold prices."
        )
    return ""


def build_verdict(
    analysis: LeadAnalysis,
    runtime_settings: Any,
    *,
    source: str = "retail",
    report_url: str = "",
) -> dict[str, Any]:
    """Turn a LeadAnalysis into a concise BUY / WATCH / PASS verdict card payload."""
    target_profit = float(getattr(runtime_settings, "min_net_profit_gbp", 30.0) or 30.0)
    buy_gbp = float(analysis.extracted.buy_price_gbp or 0.0)
    sold_gbp = float(analysis.research.avg_sold_price_gbp or 0.0)

    sized = with_postage(
        runtime_settings,
        analysis.extracted.title,
        buy_gbp,
        analysis.extracted.category,
    )
    cfg = FeeConfig.from_settings(sized)
    matrix = compute_payout_matrix(
        buy_price_gbp=buy_gbp,
        avg_sold_price_gbp=sold_gbp,
        cfg=cfg,
        cashback_pct=0.0,
    )
    # Use eBay UK Private Seller as the conservative primary benchmark (0% FVF + tracked UK postage)
    ebay_private = next((r for r in matrix.rows if r.platform == EBAY_PRIVATE), matrix.best)
    best_row = matrix.best or ebay_private
    net_gbp = round(ebay_private.net_profit_gbp, 2) if ebay_private else round(analysis.roi.net_profit_gbp, 2)
    roi_pct = round(ebay_private.roi_pct, 1) if ebay_private else round(analysis.roi.net_roi_pct, 1)
    max_buy = max_safe_buy_price(
        sold_gbp,
        target_profit_gbp=target_profit,
        fee_pct=0.0,
        postage_gbp=cfg.postage_gbp,
        packaging_gbp=cfg.packaging_gbp,
    )

    comps = analysis.research.comps or []
    sold_30d = sold_in_30_days(comps)
    speed_label = speed_rating(sold_30d) or ("No recent dates" if comps else "Unknown")
    val = judge(
        analysis.extracted.title,
        sold_gbp,
        getattr(analysis.research, "price_basis", "verified") or "verified",
        comps,
    )
    conf_level = CONFIDENCE_LABELS.get(val.confidence, (val.confidence or "Low").title())
    conf_reason = "; ".join(val.reasons[:2]) if val.reasons else ""

    if net_gbp >= target_profit and val.confidence != LOW:
        verdict = "BUY"
        tone = "emerald"
        headline = f"Clears your £{target_profit:.0f} profit bar (+£{net_gbp:.2f} net · {roi_pct:.0f}% ROI on eBay Private)"
    elif net_gbp >= 10.0:
        verdict = "WATCH"
        tone = "amber"
        if val.confidence == LOW:
            headline = f"+£{net_gbp:.2f} est. net, but low price confidence — verify eBay sold listings first"
        else:
            headline = f"+£{net_gbp:.2f} net (below your £{target_profit:.0f} bar). Offer £{max_buy:.0f} max to hit £{target_profit:.0f} profit."
    else:
        verdict = "PASS"
        tone = "rose"
        if max_buy > 0:
            headline = f"Too tight at £{buy_gbp:.2f} ({'+' if net_gbp >= 0 else ''}£{net_gbp:.2f} net). Offer £{max_buy:.0f} max to hit £{target_profit:.0f} profit."
        else:
            headline = f"Pass — eBay UK median (£{sold_gbp:.2f}) leaves no margin after postage & fees."

    query_text = analysis.extracted.search_query or analysis.extracted.title
    ebay_sold_url = f"https://www.ebay.co.uk/sch/i.html?_nkw={quote_plus(query_text)}&LH_Sold=1&LH_Complete=1"

    return {
        "verdict": verdict,
        "tone": tone,
        "headline": headline,
        "title": analysis.extracted.title,
        "buy_price_gbp": round(buy_gbp, 2),
        "sold_median_gbp": round(sold_gbp, 2),
        "net_profit_gbp": net_gbp,
        "roi_pct": roi_pct,
        "target_profit_gbp": round(target_profit, 2),
        "max_buy_gbp": max_buy,
        "best_platform": best_row.platform if best_row else EBAY_PRIVATE,
        "best_net_gbp": round(best_row.net_profit_gbp, 2) if best_row else net_gbp,
        "postage_gbp": round(cfg.postage_gbp + cfg.packaging_gbp, 2),
        "sold_30d": sold_30d,
        "speed_label": speed_label,
        "confidence_level": conf_level,
        "confidence_reason": conf_reason,
        "comp_count": len(comps),
        "payout_rows": matrix.rows_as_dicts(),
        "comps": [
            {
                "title": c.title,
                "price_gbp": round(float(c.price_gbp), 2),
                "sold_date": c.sold_date or "",
                "url": c.url or "",
            }
            for c in comps[:5]
        ],
        "ebay_sold_url": ebay_sold_url,
        "warning": counterfeit_warning(analysis.extracted.title, source),
        "report_url": report_url,
        "source": source,
    }


async def analyze_text_check(
    engine: Any,
    query: str,
    buy_price_gbp: float,
    runtime_settings: Any,
    *,
    source: str = "retail",
) -> LeadAnalysis:
    """Run MarketResearchEngine on a manually typed product/model + asking price."""
    clean_title = " ".join((query or "").strip().split())[:180]
    retailer = "FB Marketplace / Vinted" if (source or "").lower() in {"marketplace", "p2p", "vinted", "facebook"} else "Quick Check"
    extracted = ExtractedLead(
        is_product_lead=True,
        title=clean_title,
        brand="Unknown",
        sku="N/A",
        buy_price_gbp=round(float(buy_price_gbp), 2),
        retailer=retailer,
        search_query=clean_title,
        category="quick_check",
    )
    number = lego.number_in(clean_title)
    if number and lego.is_lego_set(clean_title, "") and not lego.is_accessory(clean_title):
        extracted.search_query = f"lego {number}"
    engine._no_lego_price(extracted, number)
    analysis = await engine.analyze_extracted(extracted, runtime_settings, force_saturation_fallback=False)
    return lego.enforce(analysis, runtime_settings)

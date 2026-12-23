"""What a sale pays on each UK selling route (eBay private, eBay business, Vinted UK), worked out from fixed fees.

StockX is only a route when a real UK price in pounds is known for the product. The test of 23 Dec 2026 found no UK
sales at all for sealed cards and asking prices in US dollars only (services/stockx_check.py), so nothing gives one
today and StockX is not shown. It used to borrow eBay's price, which was a made-up profit.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

EBAY_PRIVATE = "eBay UK Private Seller"
EBAY_BUSINESS = "eBay UK Business Seller"
VINTED = "Vinted UK"
STOCKX = "StockX / Alias"
PLATFORMS = (EBAY_PRIVATE, EBAY_BUSINESS, VINTED)  # offered everywhere
KNOWN_PLATFORMS = (*PLATFORMS, STOCKX)  # also accepted on what was already logged as sold there


@dataclass(frozen=True)
class FeeConfig:
    postage_gbp: float = 4.50
    packaging_gbp: float = 0.0  # box, tape, label: paid on every route, even where the buyer pays postage
    ebay_business_fee_pct: float = 12.8
    ebay_business_order_fee_gbp: float = 0.30
    ebay_regulatory_fee_pct: float = 0.35
    stockx_fee_pct: float = 9.5
    stockx_processing_pct: float = 3.0
    stockx_shipping_gbp: float = 4.00

    @classmethod
    def from_settings(cls, runtime_settings: Any) -> "FeeConfig":
        def _get(name: str, default: float) -> float:
            val = getattr(runtime_settings, name, None)
            return float(val) if val is not None else default

        from app.services.postage import _SizedRuntime, packaging_cost

        packaging = packaging_cost(runtime_settings)
        postage = _get("default_shipping_gbp", 4.50)
        if isinstance(runtime_settings, _SizedRuntime):
            postage = max(postage - packaging, 0.0)  # sized settings carry packaging inside the postage figure
        return cls(
            postage_gbp=round(postage, 2),
            packaging_gbp=packaging,
            ebay_business_fee_pct=_get("ebay_business_fee_pct", 12.8),
            ebay_business_order_fee_gbp=_get("ebay_business_order_fee_gbp", 0.30),
            ebay_regulatory_fee_pct=_get("ebay_regulatory_fee_pct", 0.35),
            stockx_fee_pct=_get("stockx_fee_pct", 9.5),
            stockx_processing_pct=_get("stockx_processing_pct", 3.0),
            stockx_shipping_gbp=_get("stockx_shipping_gbp", 4.00),
        )


@dataclass
class PayoutRow:
    platform: str
    sale_price_gbp: float
    fees_gbp: float
    postage_gbp: float
    payout_gbp: float
    net_profit_gbp: float
    roi_pct: float
    fee_breakdown: str
    is_best: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PayoutMatrix:
    buy_price_gbp: float
    cashback_pct: float
    cashback_gbp: float
    effective_cost_gbp: float
    rows: list[PayoutRow] = field(default_factory=list)

    @property
    def best(self) -> PayoutRow | None:
        return next((r for r in self.rows if r.is_best), None)

    def rows_as_dicts(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in self.rows]


def platform_fees(platform: str, sale_price_gbp: float, cfg: FeeConfig) -> tuple[float, float, str]:
    """Return (fees_gbp, seller_postage_gbp, human breakdown) for selling one unit on a platform."""
    fees, postage, breakdown = _platform_fees(platform, sale_price_gbp, cfg)
    if cfg.packaging_gbp > 0:
        return fees, round(postage + cfg.packaging_gbp, 2), f"{breakdown} + £{cfg.packaging_gbp:.2f} packaging"
    return fees, postage, breakdown


def _platform_fees(platform: str, sale_price_gbp: float, cfg: FeeConfig) -> tuple[float, float, str]:
    sold = max(float(sale_price_gbp), 0.0)
    if platform == EBAY_PRIVATE:
        return 0.0, round(cfg.postage_gbp, 2), f"0% final value fee + £{cfg.postage_gbp:.2f} tracked postage"
    if platform == EBAY_BUSINESS:
        fvf = sold * cfg.ebay_business_fee_pct / 100.0
        reg = sold * cfg.ebay_regulatory_fee_pct / 100.0
        fees = round(fvf + cfg.ebay_business_order_fee_gbp + reg, 2)
        return fees, round(cfg.postage_gbp, 2), (
            f"{cfg.ebay_business_fee_pct:g}% FVF + £{cfg.ebay_business_order_fee_gbp:.2f} order fee + "
            f"{cfg.ebay_regulatory_fee_pct:g}% regulatory + £{cfg.postage_gbp:.2f} postage"
        )
    if platform == VINTED:
        return 0.0, 0.0, "0% seller fee, buyer pays postage"
    if platform == STOCKX:
        fees = round(sold * (cfg.stockx_fee_pct + cfg.stockx_processing_pct) / 100.0, 2)
        return fees, round(cfg.stockx_shipping_gbp, 2), (
            f"{cfg.stockx_fee_pct:g}% transaction + {cfg.stockx_processing_pct:g}% processing + "
            f"£{cfg.stockx_shipping_gbp:.2f} shipping"
        )
    raise ValueError(f"Unknown exit platform: {platform}")


def net_profit_for_platform(
    platform: str, *, buy_gbp: float, sell_gbp: float, cfg: FeeConfig, cashback_gbp: float = 0.0
) -> float:
    fees, postage, _ = platform_fees(platform, sell_gbp, cfg)
    return round(sell_gbp - fees - postage - buy_gbp + cashback_gbp, 2)


def compute_payout_matrix(
    buy_price_gbp: float,
    avg_sold_price_gbp: float,
    cfg: FeeConfig | None = None,
    cashback_pct: float = 0.0,
    vinted_price_gbp: float | None = None,  # what it really sells for on Vinted UK, when known
    stockx_price_gbp: float | None = None,  # a real UK price in pounds, or StockX is left out
) -> PayoutMatrix:
    """Compute net profit (£) and ROI (%) on each UK exit platform, boosted by cashback/voucher %."""
    cfg = cfg or FeeConfig()
    buy = round(max(float(buy_price_gbp), 0.0), 2)
    sold = round(max(float(avg_sold_price_gbp), 0.0), 2)
    cb_pct = min(max(float(cashback_pct or 0.0), 0.0), 100.0)
    cashback = round(buy * cb_pct / 100.0, 2)
    effective_cost = round(buy - cashback, 2)

    rows: list[PayoutRow] = []
    for platform in KNOWN_PLATFORMS if stockx_price_gbp else PLATFORMS:
        own = {VINTED: vinted_price_gbp, STOCKX: stockx_price_gbp}.get(platform)
        price = round(own, 2) if own else sold
        fees, postage, breakdown = platform_fees(platform, price, cfg)
        if price != sold:
            breakdown += f" · sells for about £{price:.2f} on {platform.split()[0]}"
        payout = round(price - fees - postage, 2)
        net = round(payout - effective_cost, 2)
        roi = round(net / effective_cost * 100.0, 1) if effective_cost > 0 else 0.0
        rows.append(
            PayoutRow(
                platform=platform,
                sale_price_gbp=price,
                fees_gbp=fees,
                postage_gbp=postage,
                payout_gbp=payout,
                net_profit_gbp=net,
                roi_pct=roi,
                fee_breakdown=breakdown,
            )
        )

    if rows and sold > 0:
        best = max(rows, key=lambda r: (r.net_profit_gbp, -KNOWN_PLATFORMS.index(r.platform)))
        best.is_best = True

    return PayoutMatrix(
        buy_price_gbp=buy,
        cashback_pct=cb_pct,
        cashback_gbp=cashback,
        effective_cost_gbp=effective_cost,
        rows=rows,
    )


def best_exit_summary(platform: str, net_gbp: float | None, roi_pct: float | None) -> str:
    """Short alert line, e.g. 'Best on Vinted UK: +£28.50 / 63% ROI'."""
    if not platform or net_gbp is None:
        return ""
    sign = "+" if net_gbp >= 0 else "-"
    return f"Best on {platform}: {sign}£{abs(net_gbp):.2f} / {roi_pct or 0:.0f}% ROI"

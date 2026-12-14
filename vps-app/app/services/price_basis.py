"""Where a deal's sold price came from: real sales you can open, or an AI estimate (and what it rests on)."""

from __future__ import annotations

from statistics import median
from typing import Any, Iterable

VERIFIED = "verified"  # median of sold listings we could open
MIXED = "mixed"  # some real sales, some AI
AI_ESTIMATE = "ai_estimate"  # nothing we could open

MIN_VERIFIED_FOR_PRICE = 2


def is_verified_url(url: str | None) -> bool:
    url = (url or "").strip()
    return url.startswith("http") and "vertexaisearch" not in url and "/sch/" not in url


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _money(v: float) -> str:
    return f"£{v:,.2f}" if v < 100 else f"£{v:,.0f}"


def _range(prices: list[float]) -> str:
    lo, hi = min(prices), max(prices)
    return _money(lo) if round(lo, 2) == round(hi, 2) else f"{_money(lo)}–{_money(hi)}"


def _marketplaces(comps: Iterable[Any]) -> str:
    names: list[str] = []
    for c in comps:
        name = str(_get(c, "marketplace", "") or "").strip()
        if name and name not in names:
            names.append(name)
    if not names:
        return "UK marketplaces"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


OUTLIER_HIGH = 2.0  # a sale above 2x the typical price is a rare variant/graded/bundle: left out
OUTLIER_LOW = 0.4
WIDE_SPREAD = 2.5  # highest/lowest still this far apart: price at the lower end


def _quantile(ordered: list[float], q: float) -> float:
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def realistic_price(prices: Iterable[float]) -> tuple[float, str]:
    """What the item will realistically sell for, from a list of sold prices, and a plain-English note.

    Rare high sales don't drag the price up: outliers are left out, two sales count at the lower one,
    and a wide spread is priced at the lower quartile. (0.0, "") when there are no prices.
    """
    ordered = sorted(float(p) for p in prices if p and float(p) > 0)
    if not ordered:
        return 0.0, ""
    notes: list[str] = []
    if len(ordered) >= 3:
        m = median(ordered)
        high = [p for p in ordered if p > m * OUTLIER_HIGH]
        low = [p for p in ordered if p < m * OUTLIER_LOW]
        kept = [p for p in ordered if m * OUTLIER_LOW <= p <= m * OUTLIER_HIGH]
        if high:
            notes.append(f"{len(high)} unusually high sale{'s' if len(high) != 1 else ''} "
                         f"({', '.join(_money(p) for p in high[:3])}) left out")
        if low:
            notes.append(f"{len(low)} unusually low sale{'s' if len(low) != 1 else ''} left out")
        ordered = kept or ordered
    if len(ordered) <= 2:
        value = ordered[0]
        if len(ordered) == 2 and round(ordered[0], 2) != round(ordered[1], 2):
            notes.append("only 2 sales, so priced at the lower one")
    elif ordered[-1] >= ordered[0] * WIDE_SPREAD:
        value = _quantile(ordered, 0.25)
        notes.append("prices vary a lot, so priced at the lower end")
    else:
        value = median(ordered)
    note = ("Realistic price: " + "; ".join(notes) + ".") if notes else ""
    return round(value, 2), note


def verified_median(comps: Iterable[Any]) -> tuple[float | None, list[float]]:
    """Realistic price from sales whose listing we could open, when there are enough to stand on."""
    prices = [float(_get(c, "price_gbp", 0) or 0) for c in comps if is_verified_url(_get(c, "url"))]
    prices = [p for p in prices if p > 0]
    if len(prices) >= MIN_VERIFIED_FOR_PRICE:
        return realistic_price(prices)[0], prices
    return None, prices


def classify_single(comps: list[Any], *, query: str, model: str) -> tuple[str, str]:
    """(basis, plain-English explanation) for a single item's sold price."""
    real = [c for c in comps if is_verified_url(_get(c, "url"))]
    real_prices = [float(_get(c, "price_gbp", 0)) for c in real if float(_get(c, "price_gbp", 0) or 0) > 0]
    unverified = [c for c in comps if not is_verified_url(_get(c, "url"))]
    un_prices = [float(_get(c, "price_gbp", 0)) for c in unverified if float(_get(c, "price_gbp", 0) or 0) > 0]

    if len(real_prices) >= MIN_VERIFIED_FOR_PRICE:
        _, how = realistic_price(real_prices)
        return VERIFIED, (
            f"Based on {len(real_prices)} sold listings ({_range(real_prices)}) on {_marketplaces(real)} "
            f"found by searching “{query}”. Each one opens the exact sale below." + (f" {how}" if how else "")
        )
    q = f"“{query}”" if query else "the item"
    cap = model[:1].upper() + model[1:]
    if real_prices:
        return MIXED, (
            f"Only 1 sale could be verified ({_money(real_prices[0])} on {_marketplaces(real)}). The rest is an AI estimate: "
            f"{model} searched Google for {q} and reported "
            + (f"{len(un_prices)} more sale{'s' if len(un_prices) != 1 else ''} at {_range(un_prices)} that "
               f"{'don' if len(un_prices) != 1 else 'doesn'}'t link to a listing we could open."
               if un_prices else "a typical price without listing links.")
        )
    if un_prices:
        return AI_ESTIMATE, (
            f"AI estimate. {cap} searched Google for {q} and reported {len(un_prices)} recent sale"
            f"{'s' if len(un_prices) != 1 else ''} on {_marketplaces(unverified)} at {_range(un_prices)}, "
            f"but {'none of them linked' if len(un_prices) != 1 else 'it didn’t link'} to a listing we could open, "
            "and eBay UK's own sold results returned nothing usable. "
            "Check eBay sold listings before buying."
        )
    return AI_ESTIMATE, (
        f"AI estimate with no comparable sales. {cap} searched Google for {q} and gave a typical price, "
        "but no individual sales were found. Treat it as a rough guide and check eBay sold listings before buying."
    )


def classify_bundle(items: list[Any]) -> tuple[str, str]:
    priced_real = [i for i in items if _get(i, "price_source") == "ebay_sold"]
    ai = [i for i in items if _get(i, "price_source") == "ai_estimate"]
    none = [i for i in items if not _get(i, "price_source")]
    total = len(items)
    if total and len(priced_real) == total:
        return VERIFIED, f"All {total} items priced from the median of real eBay UK sales for each item, then added up."
    names = lambda group: ", ".join(str(_get(i, "name", ""))[:40] for i in group[:3]) + ("…" if len(group) > 3 else "")
    parts = []
    if priced_real:
        parts.append(f"{len(priced_real)} of {total} items from real eBay UK sales")
    if ai:
        parts.append(f"{len(ai)} AI estimate{'s' if len(ai) != 1 else ''} from web search ({names(ai)})")
    if none:
        parts.append(f"{len(none)} with no price found, counted as £0 ({names(none)})")
    basis = MIXED if priced_real else AI_ESTIMATE
    return basis, "Each item priced separately and added up: " + "; ".join(parts) + "."


LABELS = {
    VERIFIED: ("Real sales", "verified"),
    MIXED: ("Partly AI estimate", "mixed"),
    AI_ESTIMATE: ("AI estimate", "ai"),
}


def price_basis(deal: Any) -> dict[str, str]:
    """Template helper. Uses what was stored at analysis time; derives it for older deals."""
    basis = (getattr(deal, "price_basis", "") or "").strip()
    note = (getattr(deal, "price_basis_note", "") or "").strip()
    if not basis:
        bundle = getattr(deal, "bundle_items", None) or []
        if bundle:
            basis, note = classify_bundle(bundle)
        else:
            comps = list(getattr(deal, "comps", None) or [])
            n_real = sum(1 for c in comps if is_verified_url(c.url))
            if n_real >= MIN_VERIFIED_FOR_PRICE:
                basis = VERIFIED
                note = (f"Researched before price explanations were recorded: {n_real} of the sales below open the exact "
                        "listing. Re-run research to recalculate the price from those sales.")
            else:
                basis, note = classify_single(comps, query="", model="the AI")
    label, tone = LABELS.get(basis, LABELS[AI_ESTIMATE])
    return {"basis": basis, "label": label, "tone": tone, "note": note}

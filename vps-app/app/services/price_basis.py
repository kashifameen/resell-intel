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


def verified_median(comps: Iterable[Any]) -> tuple[float | None, list[float]]:
    """Median of sales whose listing we could open, when there are enough to stand on."""
    prices = [float(_get(c, "price_gbp", 0) or 0) for c in comps if is_verified_url(_get(c, "url"))]
    prices = [p for p in prices if p > 0]
    if len(prices) >= MIN_VERIFIED_FOR_PRICE:
        return round(median(prices), 2), prices
    return None, prices


def classify_single(comps: list[Any], *, query: str, model: str) -> tuple[str, str]:
    """(basis, plain-English explanation) for a single item's sold price."""
    real = [c for c in comps if is_verified_url(_get(c, "url"))]
    real_prices = [float(_get(c, "price_gbp", 0)) for c in real if float(_get(c, "price_gbp", 0) or 0) > 0]
    unverified = [c for c in comps if not is_verified_url(_get(c, "url"))]
    un_prices = [float(_get(c, "price_gbp", 0)) for c in unverified if float(_get(c, "price_gbp", 0) or 0) > 0]

    if len(real_prices) >= MIN_VERIFIED_FOR_PRICE:
        return VERIFIED, (
            f"Median of {len(real_prices)} sold listings ({_range(real_prices)}) on {_marketplaces(real)} "
            f"found by searching “{query}”. Each one opens the exact sale below."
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

"""Where a deal's sold price came from: real sales you can open, or an AI estimate (and what it rests on)."""

from __future__ import annotations

from typing import Any, Iterable

from app.services.valuation import WIDE_SPREAD, Valuation, value_prices, value_sales  # noqa: F401  (WIDE_SPREAD is used elsewhere)

VERIFIED = "verified"  # median of sold listings we could open
MIXED = "mixed"  # some real sales, some AI
AI_ESTIMATE = "ai_estimate"  # nothing we could open
AI_FOUND = "ai_found"  # sales an AI says it found, which the app has not opened (services/claude_backlog.py)
ASK_ESTIMATE = "ask_estimate"  # too few eBay sales: what other UK shops ask (services/ask_estimate.py)
ASK_LABEL = "Retail Ask Estimate (Low eBay Comps)"

ONE_SALE_NOTE = "Priced from only 1 eBay UK sale"
ONE_EACH_NOTE = "from only 1 eBay UK sale each"
NO_SALE_NOTE = "No eBay UK sale could be used, so there is no price"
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


def realistic_price(prices: Iterable[float], ages: Iterable[float | None] | None = None) -> tuple[float, str]:
    """What the item will realistically sell for, from a list of sold prices, and a plain-English note.

    The work is done in services/valuation.py. Pass the ages in days when they are known, so that recent sales count for more.
    (0.0, "") when there are no prices."""
    v = value_prices(prices, ages)
    return v.price, v.note


def realistic_of(comps: Iterable[Any]) -> tuple[float, str]:
    """The same from sales with their dates."""
    v = value_sales("", list(comps))
    return v.price, v.note


def verified_median(comps: Iterable[Any]) -> tuple[float | None, list[float]]:
    """Realistic price from sales whose listing we could open, when there are enough to stand on."""
    real = [c for c in comps if is_verified_url(_get(c, "url")) and float(_get(c, "price_gbp", 0) or 0) > 0]
    prices = [float(_get(c, "price_gbp")) for c in real]
    return (realistic_of(real)[0] if len(real) >= MIN_VERIFIED_FOR_PRICE else None), prices


def classify_single(comps: list[Any], *, query: str, model: str) -> tuple[str, str]:
    """(basis, plain-English explanation) for a single item's sold price."""
    real = [c for c in comps if is_verified_url(_get(c, "url"))]
    real_prices = [float(_get(c, "price_gbp", 0)) for c in real if float(_get(c, "price_gbp", 0) or 0) > 0]
    unverified = [c for c in comps if not is_verified_url(_get(c, "url"))]
    un_prices = [float(_get(c, "price_gbp", 0)) for c in unverified if float(_get(c, "price_gbp", 0) or 0) > 0]

    if len(real_prices) >= MIN_VERIFIED_FOR_PRICE:
        _, how = realistic_of([c for c in real if float(_get(c, "price_gbp", 0) or 0) > 0])
        return VERIFIED, (
            f"Based on {len(real_prices)} sold listings ({_range(real_prices)}) on {_marketplaces(real)} "
            f"found by searching “{query}”. Each one opens the exact sale below." + (f" {how}" if how else "")
        )
    q = f"“{query}”" if query else "the item"
    cap = model[:1].upper() + model[1:]
    if real_prices and not model:  # nobody searched the web for more
        return MIXED, f"{ONE_SALE_NOTE} ({_money(real_prices[0])}). Check eBay's sold listings before buying."
    if real_prices:
        return MIXED, (
            f"Only 1 sale could be verified ({_money(real_prices[0])} on {_marketplaces(real)}). The rest is an AI estimate: "
            f"{model} searched Google for {q} and reported "
            + (f"{len(un_prices)} more sale{'s' if len(un_prices) != 1 else ''} at {_range(un_prices)} that "
               f"{'don' if len(un_prices) != 1 else 'doesn'}'t link to a listing we could open."
               if un_prices else "a typical price without listing links.")
        )
    if not un_prices and not model:
        return AI_ESTIMATE, f"{NO_SALE_NOTE}. Check eBay's sold listings before buying."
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


def classify_bundle(items: list[Any], *, web: bool = True) -> tuple[str, str]:
    """``web``: an AI may have searched the web for what eBay's own sales did not settle."""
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
        parts.append(f"{len(ai)} {'from a single sale or an AI estimate' if web else ONE_EACH_NOTE} ({names(ai)})")
    if none:
        parts.append(f"{len(none)} with no price found, counted as £0 ({names(none)})")
    basis = MIXED if priced_real or not web else AI_ESTIMATE
    return basis, "Each item priced separately and added up: " + "; ".join(parts) + "."


POSTED_VALUE = "posted_value"

LABELS = {
    VERIFIED: ("Real sales", "verified"),
    MIXED: ("Partly AI estimate", "mixed"),
    AI_ESTIMATE: ("AI estimate", "ai"),
    AI_FOUND: ("Found by Claude, not checked", "mixed"),
    ASK_ESTIMATE: (ASK_LABEL, "ask"),
    POSTED_VALUE: ("Posted value", "mixed"),
}


def sales_behind(deal: Any) -> int:
    """How many sold prices the value rests on (more than the twelve that are kept with the deal, sometimes)."""
    used = getattr(deal, "comps_used", None)
    if used:
        return int(used)
    try:
        return len(deal.comps or [])
    except Exception:  # detached row whose sold prices were never loaded
        return 0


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
    if basis == VERIFIED and 0 < (sales := sales_behind(deal)) < 3:
        label = f"Real sales (only {sales})"
    elif basis == MIXED and note.startswith(ONE_SALE_NOTE):
        label = "Only 1 real sale"
    elif basis == MIXED and ONE_EACH_NOTE in note:
        label = "Few real sales"
    elif note.startswith(NO_SALE_NOTE):
        label = "No price"
    return {"basis": basis, "label": label, "tone": tone, "note": note}

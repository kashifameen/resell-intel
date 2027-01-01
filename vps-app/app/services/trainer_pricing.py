"""Part 2 (1 Jan 2027): Trainer valuation, size-band medians, 14-day recency/trend, Euro shop guard, and day-after recheck.

Key rules:
- One stored value per shoe (keyed by style code when present, else streetwear.key(title)) with its date,
  reused for later posts of the same shoe without spending another CompsAPI search.
- Euro-priced posts (EUR / € without GBP) may use or fill the stored value, but are never deals by themselves
  ("EU shop, import costs not included").
- Size-band medians computed strictly from already-fetched, release/age-cleaned sales (UK 3-6.5, 7-11, 11.5+);
  under 3 sales -> "too few sales"; never mix sizes, children's pairs, or older releases.
- Prefer sales from the last 14 days when >= 5 exist, and flag when the price is falling.
- New releases with no sales yet -> "value not known yet"; eligible for one day-after recheck.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any, Sequence

from sqlalchemy import select

from app.models import TrainerValue
from app.services import streetwear
from app.services.postage import with_postage
from app.services.research import calculate_uk_roi
from app.services.sales_speed import _day as parse_sale_day, sold_in_30_days

logger = logging.getLogger("resell-intel.trainer-pricing")

EU_NOTE = "EU shop, import costs not included"
VALUE_NOT_KNOWN = "value not known yet"
TOO_FEW_SALES = "too few sales"
CACHE_MAX_AGE_DAYS = 7
RECENT_DAYS = 14
RECENT_MIN_SALES = 5
FALLING_RATIO = 0.90  # last 14d median <= 90% of earlier median (with >=3 sales each)

_EURO_PRICE_RE = re.compile(
    r"(?:€\s*\d[\d,]*(?:\.\d{1,2})?|\d[\d,]*(?:\.\d{1,2})?\s*€|\bEUR\s*\d[\d,]*(?:\.\d{1,2})?|\b\d[\d,]*(?:\.\d{1,2})?\s*EUR\b)",
    re.IGNORECASE,
)
_GBP_PRICE_RE = re.compile(r"(?:£\s*\d[\d,]*(?:\.\d{1,2})?|\b\d[\d,]*(?:\.\d{1,2})?\s*GBP\b)", re.IGNORECASE)
_EU_TLD_RE = re.compile(r"^https?://[^/]+\.(?:de|fr|nl|it|es|be|at|pt|se|dk|pl|eu)(?:/|$)", re.IGNORECASE)

SIZE_BANDS: tuple[tuple[str, float, float], ...] = (
    ("UK 3-6.5", 3.0, 6.5),
    ("UK 7-11", 7.0, 11.0),
    ("UK 11.5+", 11.5, 20.0),
)


def is_euro_post(text: str, url: str = "") -> bool:
    """True when a post is priced in Euros (with no GBP price) or links to an EU-only TLD without a GBP price."""
    body = text or ""
    has_gbp = bool(_GBP_PRICE_RE.search(body))
    if has_gbp:
        return False
    if _EURO_PRICE_RE.search(body):
        return True
    if url and _EU_TLD_RE.match(url):
        return True
    return False


def style_code_of(title: str) -> str:
    """Primary full style code (e.g. IO6261-001 or M990GL6) from a trainer title, else ''."""
    said = streetwear.read(title or "")
    for style, colour in said.codes:
        if colour:
            return f"{style}-{colour}".upper()
    for style, _ in said.codes:
        if len(style) >= 6:
            return style.upper()
    return ""


def shoe_value_key(title: str) -> str:
    """Stable lookup key for one shoe: style code first, else normalised streetwear key."""
    code = style_code_of(title)
    if code:
        return f"code:{code}"
    k = streetwear.key(title or "")
    if k:
        return f"name:{k}"
    return f"raw:{' '.join((title or '').lower().split())[:120]}"


def _band_for_sizes(sizes: list[float]) -> str | None:
    """Return the single size band if all extracted UK sizes fall in one band, else None (never mix bands)."""
    if not sizes:
        return None
    matched = set()
    for s in sizes:
        placed = False
        for label, lo, hi in SIZE_BANDS:
            if lo <= s <= hi:
                matched.add(label)
                placed = True
                break
        if not placed:
            return None
    return next(iter(matched)) if len(matched) == 1 else None


def _filter_release_and_kids(title: str, sales: Sequence[Any], today: date | None = None) -> list[Any]:
    """Keep matching adult/same-release sales WITHOUT trimming non-usual UK size bands (so UK 3-6.5 & 11.5+ stay intact)."""
    day = today or date.today()
    said = streetwear.read(title or "")
    is_adult = not bool(said.ages & streetwear._YOUNG)
    ours_codes = {style + colour for style, colour in said.codes if colour}
    valid = [c for c in (sales or []) if float(getattr(c, "price_gbp", 0) or 0) > 0]
    out: list[Any] = []
    for c in valid:
        ctitle = getattr(c, "title", "") or ""
        csaid = streetwear.read(ctitle)
        if is_adult and (csaid.ages & streetwear._YOUNG):
            continue
        code = streetwear._code_of(ctitle)
        if code and ours_codes and code not in ours_codes:
            continue
        if code and not ours_codes and streetwear._old_code(code):
            continue
        if csaid.season and streetwear._old(csaid.season, day):
            continue
        out.append(c)
    return out


def size_band_summary(
    title: str,
    sales: Sequence[Any],
    today: date | None = None,
    *,
    already_filtered: bool = False,
) -> list[dict[str, Any]]:
    """Compute per-band median and count (UK 3-6.5, UK 7-11, UK 11.5+) from already-fetched sales."""
    cleaned = list(sales) if already_filtered else _filter_release_and_kids(title, sales, today=today)
    buckets: dict[str, list[float]] = {label: [] for label, _, _ in SIZE_BANDS}
    for c in cleaned:
        sizes = streetwear._sizes_of(getattr(c, "title", "") or "")
        band = _band_for_sizes(sizes)
        if band is not None:
            buckets[band].append(float(c.price_gbp))

    out: list[dict[str, Any]] = []
    for label, _, _ in SIZE_BANDS:
        prices = buckets[label]
        n = len(prices)
        if n >= 3:
            med = round(float(median(prices)), 2)
            out.append({"band": label, "count": n, "median_gbp": med, "label": f"£{med:.0f} ({n} sales)"})
        else:
            out.append({"band": label, "count": n, "median_gbp": None, "label": TOO_FEW_SALES})
    return out


def pick_trainer_median(sales: Sequence[Any], today: date | None = None) -> tuple[float, float | None, bool, str]:
    """Return (chosen_median_gbp, recent_14d_median_gbp, price_falling, falling_note).

    Prefers sales from the last 14 days when >= 5 exist. Flags falling price when >= 3 recent (<=14d)
    sales have a median at least 10% below >= 3 older (>14d) sales.
    """
    day = today or date.today()
    valid = [c for c in (sales or []) if float(getattr(c, "price_gbp", 0) or 0) > 0]
    if not valid:
        return 0.0, None, False, ""

    recent_prices: list[float] = []
    older_prices: list[float] = []
    all_prices: list[float] = []
    for c in valid:
        p = float(c.price_gbp)
        all_prices.append(p)
        d = parse_sale_day(getattr(c, "sold_date", "") or "")
        if d is not None:
            age = (day - d).days
            if 0 <= age <= RECENT_DAYS:
                recent_prices.append(p)
            elif age > RECENT_DAYS:
                older_prices.append(p)

    med_14d = round(float(median(recent_prices)), 2) if recent_prices else None
    chosen = med_14d if len(recent_prices) >= RECENT_MIN_SALES and med_14d is not None else round(float(median(all_prices)), 2)

    falling = False
    falling_note = ""
    if len(recent_prices) >= 3 and len(older_prices) >= 3 and med_14d is not None:
        med_older = round(float(median(older_prices)), 2)
        if med_older > 0 and med_14d <= med_older * FALLING_RATIO:
            drop_pct = round((1.0 - med_14d / med_older) * 100.0)
            falling = True
            falling_note = f"Price falling (-{drop_pct}%): £{med_14d:.0f} last 14d vs £{med_older:.0f} earlier"

    return chosen, med_14d, falling, falling_note


def paying_size_bands(
    bands: Sequence[dict[str, Any]],
    *,
    buy_price_gbp: float,
    fee_pct: float = 0.0,
    shipping_gbp: float = 4.50,
    min_net_profit_gbp: float = 15.0,
    min_roi_pct: float = 25.0,
) -> list[dict[str, Any]]:
    """Return size bands whose median clears the owner's profit and ROI bar."""
    if not buy_price_gbp or buy_price_gbp <= 0:
        return []
    paying: list[dict[str, Any]] = []
    for row in bands or []:
        med = row.get("median_gbp")
        if med is None or med <= 0:
            continue
        roi = calculate_uk_roi(
            buy_price_gbp=buy_price_gbp,
            avg_sold_price_gbp=float(med),
            fee_pct=fee_pct,
            shipping_gbp=shipping_gbp,
            min_roi_pct=min_roi_pct,
            min_net_profit_gbp=min_net_profit_gbp,
        )
        if roi.qualified:
            paying.append({
                "band": row["band"],
                "median_gbp": float(med),
                "count": int(row.get("count") or 0),
                "net_profit_gbp": roi.net_profit_gbp,
                "roi_pct": roi.net_roi_pct,
            })
    return paying


def _aware_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


class TrainerValueCache:
    """Persistent one-value-per-shoe store (by style code, else normalised name) with valuation date."""

    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory

    def get(self, title: str, *, now: datetime | None = None, max_age_days: int = CACHE_MAX_AGE_DAYS) -> TrainerValue | None:
        key = shoe_value_key(title)
        ts = _aware_utc(now or datetime.now(timezone.utc))
        with self.session_factory() as db:
            row = db.get(TrainerValue, key)
            if row is None:
                return None
            valued_at = _aware_utc(row.valued_at)
            if ts - valued_at > timedelta(days=max_age_days):
                return None
            db.expunge(row)
            return row

    def put(
        self,
        title: str,
        sales: Sequence[Any],
        *,
        now: datetime | None = None,
        release_date: date | None = None,
        uk_shop_url: str = "",
        buy_price_gbp: float | None = None,
    ) -> TrainerValue:
        ts = _aware_utc(now or datetime.now(timezone.utc))
        today = ts.date()
        key = shoe_value_key(title)
        code = style_code_of(title)
        band_sales = _filter_release_and_kids(title, sales, today=today)
        overall_sales = streetwear.considered(title or "", band_sales, today=today) if band_sales else []
        chosen, med_14d, falling, falling_note = pick_trainer_median(overall_sales, today=today)
        bands = size_band_summary(title, band_sales, today=today, already_filtered=True)
        sold_30d = sold_in_30_days(band_sales, today=today) or 0
        status = "valued" if chosen > 0 else "no_sales_yet"

        with self.session_factory() as db:
            row = db.get(TrainerValue, key) or TrainerValue(shoe_key=key)
            row.title = (title or "")[:300]
            row.style_code = code[:40]
            row.median_gbp = chosen
            row.recent_14d_median_gbp = med_14d
            row.price_falling = falling
            row.falling_note = falling_note[:160]
            row.sold_30d = sold_30d
            row.total_sales = len(band_sales)
            row.size_bands_json = json.dumps(bands)
            row.status = status
            if release_date is not None:
                row.release_date = release_date.isoformat()
            elif not row.release_date and status == "no_sales_yet":
                row.release_date = today.isoformat()
            if uk_shop_url:
                row.uk_shop_url = uk_shop_url[:500]
            if buy_price_gbp and buy_price_gbp > 0:
                row.last_uk_price_gbp = round(float(buy_price_gbp), 2)
            row.valued_at = ts
            row.updated_at = ts
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
            return row

    def due_for_day_after_recheck(self, *, today: date | None = None) -> list[TrainerValue]:
        """New releases with no sales yet that are ready for their single day-after check."""
        day = today or date.today()
        out: list[TrainerValue] = []
        with self.session_factory() as db:
            rows = db.execute(
                select(TrainerValue).where(
                    TrainerValue.status == "no_sales_yet",
                    TrainerValue.rechecked_after_release.is_(False),
                )
            ).scalars().all()
            for r in rows:
                try:
                    rel = date.fromisoformat(r.release_date) if r.release_date else r.valued_at.date()
                except ValueError:
                    rel = r.valued_at.date()
                if day >= rel + timedelta(days=1):
                    db.expunge(r)
                    out.append(r)
        return out

    def mark_rechecked(self, shoe_key: str) -> None:
        with self.session_factory() as db:
            row = db.get(TrainerValue, shoe_key)
            if row is not None:
                row.rechecked_after_release = True
                row.updated_at = datetime.now(timezone.utc)
                db.commit()


def trainer_card_summary(deal: Any, runtime_settings: Any = None, trainer_cache: TrainerValueCache | None = None) -> dict[str, Any] | None:
    """Build trainer-specific card display data (size bands, paying sizes, falling trend, EU/unknown notes)."""
    title = getattr(deal, "title", "") or ""
    if streetwear.kind_of(title) != streetwear.SNEAKERS:
        return None

    try:
        comps = list(getattr(deal, "comps", None) or [])
    except Exception:  # detached SQLAlchemy row whose comps were not loaded
        comps = []

    buy = float(getattr(deal, "buy_price_gbp", 0) or 0)
    raw_text = getattr(deal, "raw_text", "") or ""
    buy_url = getattr(deal, "buy_url", "") or ""
    eu_flag = is_euro_post(raw_text, buy_url)

    bands: list[dict[str, Any]] = []
    chosen = 0.0
    med_14d: float | None = None
    falling = False
    falling_note = ""

    if comps:
        band_sales = _filter_release_and_kids(title, comps)
        overall_sales = streetwear.considered(title, band_sales) if band_sales else []
        chosen, med_14d, falling, falling_note = pick_trainer_median(overall_sales)
        bands = size_band_summary(title, band_sales, already_filtered=True)
    elif trainer_cache is not None:
        cached = trainer_cache.get(title)
        if cached is not None:
            try:
                bands = json.loads(cached.size_bands_json or "[]")
            except (TypeError, ValueError):
                bands = []
            chosen = float(cached.median_gbp or 0.0)
            med_14d = cached.recent_14d_median_gbp
            falling = bool(cached.price_falling)
            falling_note = cached.falling_note or ""

    raw_deal_fee = getattr(deal, "fee_pct_used", None)
    fee_pct = float(raw_deal_fee) if raw_deal_fee is not None else 0.0
    raw_deal_ship = getattr(deal, "shipping_gbp", None)
    ship_gbp = float(raw_deal_ship) if raw_deal_ship is not None else 4.50
    min_net = float(getattr(runtime_settings, "min_net_profit_gbp", 15.0) if runtime_settings is not None else 15.0)
    min_roi = float(getattr(runtime_settings, "min_roi_pct", 25.0) if runtime_settings is not None else 25.0)
    if runtime_settings is not None:
        sized = with_postage(runtime_settings, title, buy, getattr(deal, "category", "sneakers"))
        raw_fee = getattr(sized, "platform_fee_pct", None)
        fee_pct = float(raw_fee) if raw_fee is not None else fee_pct
        raw_ship = getattr(sized, "default_shipping_gbp", None)
        ship_gbp = float(raw_ship) if raw_ship is not None else ship_gbp

    paying = paying_size_bands(
        bands,
        buy_price_gbp=buy,
        fee_pct=fee_pct,
        shipping_gbp=ship_gbp,
        min_net_profit_gbp=min_net,
        min_roi_pct=min_roi,
    )
    avg_sold = float(getattr(deal, "avg_sold_price_gbp", 0) or 0)
    status_note = VALUE_NOT_KNOWN if avg_sold <= 0 and not comps else ""
    return {
        "style_code": style_code_of(title),
        "size_bands": bands,
        "paying_sizes": paying,
        "median_14d_gbp": med_14d,
        "chosen_median_gbp": chosen or avg_sold,
        "price_falling": falling,
        "falling_note": falling_note,
        "eu_note": EU_NOTE if eu_flag else "",
        "status_note": status_note,
        "sold_30d": getattr(deal, "sold_30d_count", None),
    }

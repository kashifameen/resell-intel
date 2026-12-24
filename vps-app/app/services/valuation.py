"""What one new unit will really sell for, as a range, and how sure we are of it.

Every price in the app comes from here. It works on the sold prices a check already paid for, so it costs no searches.

1. Recent sales count for more: full weight for 14 days, then half as much for every 14 days after that. A sale of last week
   says more about next week than one from two months ago. But no single sale counts for more than a third of the price.
2. Oddities are left out: prices far from the rest by the median absolute deviation or outside the interquartile fences
   (job lots, empty boxes, damaged stock, one inflated sale). A low price that two recent sales share is a price cut, not an
   oddity, and stays.
3. Three prices come out: conservative (25th percentile), market (weighted median) and optimistic (75th percentile). The
   profit is worked out at the market price, or at the conservative one when the sales disagree too much.
4. A confidence score (0-100) from the number of sales, how well they agree, how recent they are and how closely their titles
   match, with the reasons it is not higher in plain English.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from statistics import median
from typing import Any, Iterable, Sequence

FULL_WEIGHT_DAYS = 14
HALF_LIFE_DAYS = 14.0
MIN_WEIGHT = 0.03
UNDATED_AGE = 30  # a sale without a date counts like one of a month ago
MAX_UNITS_WEIGHT = 3.0  # one listing that sold many copies says more than one sale, but never drowns the others

HARD_HIGH, HARD_LOW = 2.0, 0.4  # past these times the typical price it is something else, whatever the spread
MAD_LIMIT = 3.5
MIN_HIGH, MAX_LOW = 1.25, 0.7  # closer to the typical price than this is ordinary eBay variation, never an oddity
WIDE_SPREAD = 2.5  # dearest over cheapest sale, still this far apart: price at the lower end
SCATTERED = 1.6  # dearest / cheapest of what is left: with few sales nobody can say what the next one brings
WIDE_BAND = 0.5  # the middle half of the sales covers more than half the market price

HIGH, MEDIUM, LOW = "high", "medium", "low"
CONFIDENCE_LABELS = {HIGH: "High confidence", MEDIUM: "Medium confidence", LOW: "Low confidence"}
HIGH_FROM, MEDIUM_FROM = 70, 45
FEW = 3  # clean sales below this are too few to be sure of anything
PLENTY = 6
STALE_DAYS = 60


def money(v: float) -> str:
    return f"£{v:,.2f}" if v < 100 else f"£{v:,.0f}"


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def sale_day(text: Any) -> date | None:
    text = str(text or "").strip()
    for fmt, size in (("%Y-%m-%d", 10), ("%d %b %Y", 11), ("%d/%m/%Y", 10)):
        try:
            return datetime.strptime(text[:size].strip(" ,"), fmt).date()
        except ValueError:
            continue
    return None


def age_in_days(sold_date: Any, today: date | None = None) -> int | None:
    day = sale_day(sold_date)
    if day is None:
        return None
    return max(0, ((today or datetime.now(timezone.utc).date()) - day).days)


def weight_of(age: float | None, units: int = 1) -> float:
    age = UNDATED_AGE if age is None else age
    recency = 1.0 if age <= FULL_WEIGHT_DAYS else max(MIN_WEIGHT, 0.5 ** ((age - FULL_WEIGHT_DAYS) / HALF_LIFE_DAYS))
    return recency * min(MAX_UNITS_WEIGHT, max(1, int(units or 1)) ** 0.5)


def no_one_decides(weights: Sequence[float], units: Sequence[int]) -> list[float]:
    """The weights with none above a third of the total, so that the newest sale alone never sets the price. A listing that
    sold several is several sales and keeps its weight."""
    single = sorted((w for w, u in zip(weights, units) if u < FEW), reverse=True)
    if len(weights) < FEW or not single:
        return list(weights)
    cap = (sum(weights) - single[0]) / 2
    if len(single) > 1 and single[1] > cap:
        cap = sum(weights) - single[0] - single[1]
    return [min(w, cap) if u < FEW else w for w, u in zip(weights, units)]


def quantile(prices: Sequence[float], weights: Sequence[float], q: float) -> float:
    """Weighted quantile. With equal weights it is the usual one (linear between neighbours); with unequal weights each price
    fills its own share of the line, so a heavy recent sale is not dragged towards a light old one."""
    pairs = sorted((p, w) for p, w in zip(prices, weights) if w > 0)
    if not pairs:
        return 0.0
    if len(pairs) == 1:
        return pairs[0][0]
    total = sum(w for _, w in pairs)
    effective = max(1.0, total * total / sum(w * w for _, w in pairs))  # Kish: how many equal sales these are worth
    start = (effective - 1) * q / effective
    end = start + 1 / effective

    def inside(x: float) -> float:
        return min(1.0, max(0.0, (x - start) / (end - start)))

    value, done = 0.0, 0.0
    for price, weight in pairs:
        share = weight / total
        value += price * (inside(done + share) - inside(done))
        done += share
    return value / max(inside(done), 1e-9)


@dataclass
class Valuation:
    """``price`` is what the profit is worked out at. The other three are the range the user sees."""

    price: float = 0.0
    low: float = 0.0  # conservative, 25th percentile
    market: float = 0.0  # recency-weighted median
    high: float = 0.0  # optimistic, 75th percentile
    count: int = 0  # clean sales it rests on
    left_out: int = 0
    newest_days: int | None = None
    dated: int = 0
    wide: bool = False
    note: str = ""
    confidence: str = LOW
    score: int = 0
    reasons: list[str] = field(default_factory=list)  # why the confidence is not higher
    kept: list[int] = field(default_factory=list)  # positions of the clean sales in the list that came in

    @property
    def why(self) -> str:
        return "; ".join(self.reasons)


def _split(prices: list[float], ages: list[float | None], weights: list[float]) -> tuple[list[int], list[int], list[int]]:
    """(kept, too high, too low) as positions in ``prices``."""
    every = list(range(len(prices)))
    if len(prices) < 3:
        return every, [], []
    middle = quantile(prices, weights, 0.5)
    if median(prices) < middle:  # never judged from the dearer of the two ways to find the middle
        middle = median(prices)
    away = quantile([abs(p - middle) for p in prices], weights, 0.5)
    limit = MAD_LIMIT * max(1.4826 * away, 0.05 * middle)
    top, bottom = middle + limit, middle - limit
    if len(prices) >= 5:
        q1, q3 = quantile(prices, weights, 0.25), quantile(prices, weights, 0.75)
        top, bottom = min(top, q3 + 1.5 * (q3 - q1)), max(bottom, q1 - 1.5 * (q3 - q1))
    top = min(max(top, middle * MIN_HIGH), middle * HARD_HIGH)
    bottom = max(min(bottom, middle * MAX_LOW), middle * HARD_LOW)
    high = [i for i in every if prices[i] > top]
    low = [i for i in every if prices[i] < bottom]
    fresh = [i for i in low if ages[i] is not None and ages[i] <= FULL_WEIGHT_DAYS and prices[i] >= middle * HARD_LOW]
    if len(fresh) >= 2:  # what people pay now, not an empty box
        low = [i for i in low if i not in fresh]
    kept = [i for i in every if i not in high and i not in low]
    return (kept, high, low) if kept else (every, [], [])


def value_prices(prices: Iterable[float], ages: Iterable[float | None] | None = None,
                 units: Iterable[int] | None = None, tightness: float = 1.0) -> Valuation:
    """The range and the confidence for sold prices with their ages in days (None when unknown)."""
    every = [float(p or 0) for p in prices]
    all_ages = list(ages) if ages is not None else [None] * len(every)
    all_units = list(units) if units is not None else [1] * len(every)
    place = [i for i, p in enumerate(every) if p > 0]
    prices_, ages_ = [every[i] for i in place], [all_ages[i] for i in place]
    units_ = [int(all_units[i] or 1) for i in place]
    if not prices_:
        return Valuation(reasons=["no sold prices"])
    weights = no_one_decides([weight_of(a, u) for a, u in zip(ages_, units_)], units_)
    kept, high, low = _split(prices_, ages_, weights)
    notes: list[str] = []
    if high:
        dear = sorted((prices_[i] for i in high))
        notes.append(f"{len(high)} unusually high sale{'s' if len(high) != 1 else ''} ({', '.join(money(p) for p in dear[:3])}) left out")
    if low:
        notes.append(f"{len(low)} unusually low sale{'s' if len(low) != 1 else ''} left out")
    sold, when, heavy = [prices_[i] for i in kept], [ages_[i] for i in kept], [weights[i] for i in kept]
    known = [a for a in when if a is not None]
    v = Valuation(count=len(sold), left_out=len(high) + len(low), dated=len(known), newest_days=int(min(known)) if known else None,
                  kept=[place[i] for i in kept])
    if len(sold) <= 2:
        v.low = v.market = v.price = min(sold)
        v.high = max(sold)
        if round(v.low, 2) != round(v.high, 2):
            notes.append("only 2 sales, so priced at the lower one")
    else:
        v.low, v.market, v.high = (quantile(sold, heavy, q) for q in (0.25, 0.5, 0.75))
        now = [p for p, a in zip(sold, when) if a is not None and a <= FULL_WEIGHT_DAYS]
        falling = len(now) >= FEW or len(now) == 2 and max(now) <= min(now) * 1.15 and max(now) < v.market * 0.8
        if falling and median(now) < v.market:  # a price that is falling is worth what it fetches now
            v.market = median(now)
            v.low = min(v.low, quantile(now, [1.0] * len(now), 0.25))
        v.wide = max(sold) >= min(sold) * WIDE_SPREAD or (v.high - v.low) > WIDE_BAND * v.market
        old = v.newest_days is not None and v.newest_days > STALE_DAYS
        v.price = v.low if v.wide or old else v.market
        if v.wide:
            notes.append("prices vary a lot, so priced at the lower end")
        elif old:
            notes.append("no recent sale, so priced at the lower end")
    v.price, v.low, v.market, v.high = (round(x, 2) for x in (v.price, v.low, v.market, v.high))
    v.note = ("Realistic price: " + "; ".join(notes) + ".") if notes else ""
    _judge(v, sold, tightness)
    return v


def _judge(v: Valuation, sold: list[float], tightness: float) -> None:
    """Fill in the confidence: points for each of the four things, then a ceiling for anything that alone makes it unsure."""
    band = (v.high - v.low) / v.market if v.market else 1.0
    sample = 40 * min(1.0, v.count / 8)
    agree = 30 * (1 - min(1.0, max(0.0, (band - 0.08) / 0.42)))
    age = v.newest_days
    recent = 8 if age is None else 20 if age <= 14 else 14 if age <= 30 else 8 if age <= 45 else 4 if age <= STALE_DAYS else 0
    score = sample + agree + recent + 10 * min(1.0, max(0.0, tightness))
    ceiling = 100
    low, medium = MEDIUM_FROM - 10, HIGH_FROM - 1
    reasons: list[str] = []
    spread = f"{money(min(sold))}–{money(max(sold))}"
    if v.count < FEW:
        ceiling = min(ceiling, low)
        reasons.append(f"only {v.count} sold price{'s' if v.count != 1 else ''} found")
    elif v.count < PLENTY:
        ceiling = min(ceiling, medium)
        reasons.append(f"only {v.count} sold prices")
    if v.count >= 2 and (v.wide or band > WIDE_BAND):
        ceiling = min(ceiling, low)
        reasons.append(f"sold prices disagree ({spread})")
    elif band > 0.25 or max(sold) >= min(sold) * SCATTERED:
        ceiling = min(ceiling, medium if v.count > PLENTY or max(sold) < min(sold) * SCATTERED else low)
        reasons.append(f"sold prices are spread out ({spread})")
    if age is None:
        ceiling = min(ceiling, medium)
        reasons.append("no sale dates")
    elif age > STALE_DAYS:
        ceiling = min(ceiling, low)
        reasons.append(f"the newest sale is {age} days old")
    elif age > 30:
        ceiling = min(ceiling, medium)
        reasons.append(f"the newest sale is {age} days old")
    if v.left_out and v.left_out >= v.count * 0.4:  # two groups of prices: perhaps two versions of it
        ceiling = min(ceiling, low if v.left_out >= v.count else medium)
        reasons.append(f"{v.left_out} odd prices had to be left out")
    if tightness < 0.5:
        ceiling = min(ceiling, medium)
        reasons.append("the sold titles only match loosely")
    v.score = int(round(min(score, ceiling)))
    v.confidence = HIGH if v.score >= HIGH_FROM else MEDIUM if v.score >= MEDIUM_FROM else LOW
    if v.confidence == LOW and not reasons:
        reasons.append("few, old or scattered sales")
    v.reasons = reasons


def title_tightness(title: str, sold_titles: Iterable[str]) -> float:
    """How closely the sold titles name the same thing as ours: 1.0 when they use the same words (or the same model or set number)."""
    from app.services.model_check import mentions, model_numbers
    from app.services.same_item import _BENIGN, _DESCRIBES, _set_number, _tokens, core, norm

    titles = [t for t in sold_titles if t]
    if not title or not titles:
        return 0.6  # nothing to compare: neither good nor bad
    lego = "lego" in title.lower()
    number = _set_number(norm(title)) if lego else next(iter(model_numbers(title)), "")
    want = _tokens(norm(core(title))) - _BENIGN - _DESCRIBES
    total = 0.0
    for sold in titles:
        if number and (number in norm(sold) if lego else mentions(number, sold)):
            total += 1.0
            continue
        got = _tokens(norm(sold)) - _BENIGN - _DESCRIBES
        both = want | got
        total += len(want & got) / len(both) if both else 0.0
    return min(1.0, total / len(titles) + 0.15)  # sellers always add a word or two


def value_sales(title: str, sales: Sequence[Any], today: date | None = None) -> Valuation:
    """The valuation of sales that were already found to be the same product (objects or dicts with price_gbp, sold_date, title)."""
    prices = [float(_get(s, "price_gbp", 0) or 0) for s in sales]
    ages = [age_in_days(_get(s, "sold_date"), today) for s in sales]
    units = [_get(s, "units", 1) or 1 for s in sales]
    return value_prices(prices, ages, units, tightness=title_tightness(title, [str(_get(s, "title", "") or "") for s in sales]))


# ---- on a research result or a stored deal -------------------------------------------------------------------------------
def put_on(target: Any, v: Valuation) -> None:
    """Save the range and the confidence on a MarketResearchResult or a Deal."""
    target.value_low_gbp, target.value_market_gbp, target.value_high_gbp = v.low or None, v.market or None, v.high or None
    target.comps_used = v.count
    target.price_confidence, target.confidence_score, target.confidence_note = v.confidence, v.score, v.why[:300]


def no_sales(reason: str, score: int = 10) -> Valuation:
    """A price that rests on no eBay sales at all: always low confidence, with the reason."""
    return Valuation(confidence=LOW, score=score, reasons=[reason])


def judge(title: str, price: float, basis: str, comps: Sequence[Any], *, bundle: bool = False, today: date | None = None) -> Valuation:
    """The range and confidence of a price that was reached some way: from sales, by an AI, item by item or from shops' asks."""
    from app.services.price_basis import AI_ESTIMATE, AI_FOUND, ASK_ESTIMATE, MIXED, VERIFIED, is_verified_url

    if bundle:
        v = Valuation(confidence=MEDIUM if basis == VERIFIED else LOW, score=55 if basis == VERIFIED else 25,
                      reasons=["a bundle, priced item by item"] if basis == VERIFIED else ["some items in the bundle have no real sales"])
        return v
    if basis == ASK_ESTIMATE:
        return no_sales("priced from what other UK shops ask, not from eBay sales", 25)
    sales = [c for c in comps if float(_get(c, "price_gbp", 0) or 0) > 0]
    real = [c for c in sales if is_verified_url(_get(c, "url"))]
    if basis == AI_ESTIMATE or not sales:
        return no_sales("an AI estimate, not real sales" if basis == AI_ESTIMATE else "no sold prices to check it against")
    v = value_sales(title, real if len(real) >= 2 else sales, today)
    if basis == AI_FOUND:  # whoever wrote the post may have written the "sales" too: never enough for HIGH PRIORITY
        v.confidence, v.score = LOW, min(v.score, 35)
        v.reasons = ["Claude looked these sales up and the app has not opened them, so open them before buying", *v.reasons]
    if basis == MIXED:
        v.confidence, v.score = LOW, min(v.score, 30)
        v.reasons = ["only 1 sale could be checked, the rest is an AI estimate", *[r for r in v.reasons if not r.startswith("only")]]
    if price and v.price and price < v.price * 0.98:  # priced below its sales on purpose (a cap, or a cautious estimate)
        v.low, v.market = min(v.low, price), min(v.market, price)
    return v


def judge_deal(deal: Any, today: date | None = None) -> None:
    """Fill in a deal's range and confidence from its stored sales."""
    put_on(deal, judge(deal.title or "", float(deal.avg_sold_price_gbp or 0), deal.price_basis or "", list(deal.comps or []),
                       bundle=bool(deal.bundle_items), today=today))


@dataclass
class Confidence:
    level: str
    score: int
    why: str

    @property
    def label(self) -> str:
        return CONFIDENCE_LABELS.get(self.level, "")


def confidence_of(deal: Any) -> Confidence:
    """The stored confidence, or worked out now for a deal from before it was stored."""
    level = getattr(deal, "price_confidence", "") or ""
    if level:
        return Confidence(level, int(getattr(deal, "confidence_score", 0) or 0), getattr(deal, "confidence_note", "") or "")
    try:
        found = deal.ingested_at.date() if getattr(deal, "ingested_at", None) else None
        v = judge(deal.title or "", float(deal.avg_sold_price_gbp or 0), getattr(deal, "price_basis", "") or "", list(deal.comps or []),
                  bundle=bool(getattr(deal, "bundle_items", None)), today=found)
    except Exception:  # detached row whose sold prices were never loaded
        return Confidence("", 0, "")
    return Confidence(v.confidence, v.score, v.why)


def cautious_net(deal: Any, net: float) -> float:
    """The profit shown on the page (`net`), had it only fetched the conservative price: same fees, same postage."""
    drop = max(0.0, float(deal.avg_sold_price_gbp or 0) - float(deal.value_low_gbp or deal.avg_sold_price_gbp or 0))
    return round(net - drop * (1 - float(deal.fee_pct_used or 0) / 100), 2)


def floor_net(deal: Any) -> float:
    """The profit if it only fetches the conservative price, on its best selling route (what the alert rules look at)."""
    net = deal.best_exit_net_gbp if getattr(deal, "best_exit_net_gbp", None) is not None else deal.net_profit_gbp
    low, used = getattr(deal, "value_low_gbp", None), float(getattr(deal, "avg_sold_price_gbp", 0) or 0)
    return round(float(net or 0) - max(0.0, used - low), 2) if low else round(float(net or 0), 2)


def range_line(deal: Any) -> str:
    """"Worth £98 / £105 / £112 (cautious / market / best case) · High confidence"."""
    low, market, high = (getattr(deal, f"value_{k}_gbp", None) for k in ("low", "market", "high"))
    sure = confidence_of(deal)
    parts = []
    if low and market and high:
        parts.append(f"Range £{low:.2f} cautious · £{market:.2f} market · £{high:.2f} best case")
    if sure.level:
        parts.append(sure.label + (f" ({sure.why})" if sure.level != HIGH and sure.why else ""))
    return " · ".join(parts)


def backfill(session_factory, batch: int = 200) -> int:
    """Give every deal stored before this existed its range and confidence. Changes no price. A few hundred per call, so the
    app never waits for it; returns how many this call did."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models import Deal

    with session_factory() as db:
        rows = db.execute(select(Deal).options(selectinload(Deal.comps)).where(Deal.price_confidence == "").limit(batch)).scalars().all()
        for deal in rows:
            judge_deal(deal, deal.ingested_at.date() if deal.ingested_at else None)
        db.commit()
        return len(rows)

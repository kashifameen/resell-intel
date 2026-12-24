"""Selling from stock, first in first out: a sale always takes the oldest units of the product you still hold.

Every purchase is a line of the ledger, and a line is either held or sold as a whole. Selling two of five splits the line: the
two become a sold line with their share of the cost and cashback, the other three stay held. So unsold stock is never part of
a month's profit, and the cost of what was sold is what those very units cost.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.models import Deal, LedgerEntry
from app.services.payouts import EBAY_BUSINESS, KNOWN_PLATFORMS, PLATFORMS, STOCKX, FeeConfig, platform_fees
from app.services.postage import with_postage
from app.services.product_key import comparable, product_key
from app.services.tax import uk_day

_COPIED = ("user_id", "deal_id", "title", "retailer", "sku", "actual_buy_gbp", "printed_unit_gbp", "target_exit_platform", "order_number", "bought_at", "source",
           "target_sell_gbp", "target_roi_pct", "value_gbp", "value_low_gbp", "value_market_gbp", "value_high_gbp", "value_comps", "value_sold_30d",
           "value_confidence", "value_note", "valued_at", "value_checked_at")


class NotEnoughStock(ValueError):
    pass


@dataclass
class Sale:
    rows: list[LedgerEntry]

    @property
    def units(self) -> int:
        return sum(e.quantity_bought for e in self.rows)

    @property
    def profit(self) -> float:
        return round(sum(e.realized_profit_gbp or 0.0 for e in self.rows), 2)


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _same_product(a: LedgerEntry, b: LedgerEntry) -> bool:
    """By name and code only. The deal says nothing: an order e-mail is matched to one loosely, and a post can list several things."""
    if " ".join(a.title.lower().split()) == " ".join(b.title.lower().split()):
        return True
    one, other = product_key(f"{a.title} {a.sku}" if a.sku else a.title), product_key(f"{b.title} {b.sku}" if b.sku else b.title)
    return bool(one) and one == other and comparable(a.title, b.title)


def lots(db, entry: LedgerEntry, when: datetime | None = None) -> list[LedgerEntry]:
    """Every unsold line of the same product, oldest purchase first. One logged as bought after the sale's day comes last: it can
    only be that sale's if nothing else is left (a purchase is often logged a few days late)."""
    day = uk_day(when) if when else None
    held = db.execute(select(LedgerEntry).where(
        LedgerEntry.user_id == entry.user_id, (LedgerEntry.sold_at.is_(None)) | (LedgerEntry.actual_sell_gbp.is_(None)))).scalars()
    return sorted((e for e in held if not e.is_sold and (e.id == entry.id or _same_product(e, entry))),
                  key=lambda e: (day is not None and uk_day(e.bought_at) > day, _aware(e.bought_at), e.id))


def held_together(entries: list[LedgerEntry]) -> dict[int, int]:
    """{unsold line id: how many of that product are held in all}, without comparing every line with every other."""
    held = [e for e in entries if not e.is_sold]
    groups: list[list[LedgerEntry]] = []
    index: dict[str, list[LedgerEntry]] = {}
    for e in held:
        names = [" ".join(e.title.lower().split()), product_key(f"{e.title} {e.sku}" if e.sku else e.title)]
        group = next((index[n] for n in names if n and n in index and _same_product(e, index[n][0])), None)
        if group is None:
            groups.append(group := [])
        group.append(e)
        for n in filter(None, names):
            index.setdefault(n, group)
    return {e.id: sum(x.quantity_bought for x in group) for group in groups for e in group}


def _shares(total: float, weights: list[int]) -> list[float]:
    """Pounds and pence split by weight, adding up to exactly the total."""
    out, left, units = [], round(total, 2), sum(weights)
    for w in weights[:-1]:
        out.append(round(total * w / units, 2))
        left = round(left - out[-1], 2)
    return [*out, left]


def _split(db, entry: LedgerEntry, units: int) -> LedgerEntry:
    """Take ``units`` out of a held line as a line of their own. The held line keeps its id, its target and its place."""
    part = LedgerEntry(**{name: getattr(entry, name) for name in _COPIED}, quantity_bought=units, split_from_id=entry.id)
    part.cashback_earned_gbp, entry.cashback_earned_gbp = _shares(entry.cashback_earned_gbp or 0.0, [units, entry.quantity_bought - units])
    entry.quantity_bought -= units
    db.add(part)
    return part


def sell(db, entry: LedgerEntry, runtime: Any, *, price: float, when: datetime, units: int | None = None, platform: str = "",
         fees: float | None = None, postage: float | None = None) -> Sale:
    """Sell ``units`` (the whole line when not given) at ``price`` each. ``fees`` and ``postage`` are what the sale really cost in
    all; without them they are worked out from the selling route and the size, as in every deal."""
    units = entry.quantity_bought if units is None else units
    if entry.is_sold:
        raise NotEnoughStock("This is already sold.")
    stock = lots(db, entry, when)
    held = sum(e.quantity_bought for e in stock)
    if units < 1 or units > held:
        raise NotEnoughStock(f"You hold {held} of these, so you cannot sell {units}.")
    platform = platform if platform in KNOWN_PLATFORMS else entry.target_exit_platform if entry.target_exit_platform in KNOWN_PLATFORMS else PLATFORMS[0]
    rows, left = [], units
    for lot in stock:
        if left <= 0:
            break
        take = min(left, lot.quantity_bought)
        rows.append(lot if take == lot.quantity_bought else _split(db, lot, take))
        left -= take
    return record(db, rows, runtime, price=price, when=when, platform=platform, fees=fees, postage=postage)


def record(db, rows: list[LedgerEntry], runtime: Any, *, price: float, when: datetime, platform: str, fees: float | None = None,
           postage: float | None = None) -> Sale:
    """Write one sale onto the lines it was taken from (again, when its price is put right)."""
    entry, units = rows[0], sum(e.quantity_bought for e in rows)
    category = db.execute(select(Deal.category).where(Deal.id == entry.deal_id)).scalar() if entry.deal_id else ""
    cfg = FeeConfig.from_settings(with_postage(runtime, entry.title, entry.actual_buy_gbp, category or ""))
    each_fee, each_post, _ = platform_fees(platform, price, cfg)
    each_packaging = min(cfg.packaging_gbp, each_post)
    counts = [e.quantity_bought for e in rows]
    fee_shares = _shares(each_fee * units if fees is None else fees, counts)
    post_shares = _shares((each_post - each_packaging) * units if postage is None else postage, counts)
    packaging_shares = _shares(each_packaging * units, counts)
    group = secrets.token_hex(6) if len(rows) > 1 else ""
    for e, fee, post, packaging in zip(rows, fee_shares, post_shares, packaging_shares):
        e.actual_sell_gbp, e.sold_at, e.target_exit_platform, e.sale_group = round(price, 2), when, platform, group
        e.sale_fees_gbp, e.sale_postage_gbp, e.sale_packaging_gbp = fee, post, packaging
        e.realized_profit_gbp = round(e.gross_sales_gbp - e.capital_gbp - fee - post - packaging, 2)
        e.target_hit_at = e.target_told_at = None
    return Sale(rows)


def sale_rows(db, entry: LedgerEntry) -> list[LedgerEntry]:
    """Every line the sale of this one was taken from."""
    if not entry.sale_group:
        return [entry]
    return list(db.execute(select(LedgerEntry).where(LedgerEntry.user_id == entry.user_id, LedgerEntry.sale_group == entry.sale_group)
                           .order_by(LedgerEntry.id)).scalars())


def set_profit(rows: list[LedgerEntry], profit: float) -> None:
    """The user's own figure for what was left. What the sale cost then follows from it (sale_costs)."""
    for e, share in zip(rows, _shares(profit, [e.quantity_bought for e in rows])):
        e.realized_profit_gbp, e.sale_fees_gbp, e.sale_postage_gbp, e.sale_packaging_gbp = share, None, None, None


def correct_profit(rows: list[LedgerEntry], total: float) -> None:
    """The user's own figure for what several sales made in all. The difference belongs to the newest sale, so that an earlier
    one, perhaps of another tax year, stays as it is. More than that sale's whole costs goes on to the one before it."""
    difference = round(total - sum(e.realized_profit_gbp or 0.0 for e in rows), 2)
    sales: dict[str, list[LedgerEntry]] = {}
    for e in sorted(rows, key=lambda e: (_aware(e.sold_at), e.id), reverse=True):
        sales.setdefault(e.sale_group or f"line {e.id}", []).append(e)
    left = difference
    parts = []
    for sale in sales.values():
        part = min(left, round(sum(sum(sale_costs(e)) for e in sale), 2)) if left > 0 else left
        parts.append([sale, part])
        left = round(left - part, 2)
    if left and parts:
        parts[0][1] = round(parts[0][1] + left, 2)
    for sale, part in parts:
        if part:
            for e, share in zip(sale, _shares(part, [e.quantity_bought for e in sale])):
                set_profit([e], round((e.realized_profit_gbp or 0.0) + share, 2))


def undo(db, entry: LedgerEntry) -> int:
    """Take a sale back: every line it was taken from is held again, and a part that was split off goes back into its purchase."""
    rows = sale_rows(db, entry)
    for e in rows:
        e.actual_sell_gbp = e.sold_at = e.realized_profit_gbp = e.sale_fees_gbp = e.sale_postage_gbp = e.sale_packaging_gbp = None
        e.sale_group = ""
        home = db.get(LedgerEntry, e.split_from_id) if e.split_from_id else None
        if home is not None and home.user_id == e.user_id and not home.is_sold and home.actual_buy_gbp == e.actual_buy_gbp and home.order_number == e.order_number:
            home.quantity_bought += e.quantity_bought
            home.cashback_earned_gbp = round((home.cashback_earned_gbp or 0.0) + (e.cashback_earned_gbp or 0.0), 2)
            db.delete(e)
    return len(rows)


def sale_costs(e: LedgerEntry) -> tuple[float, float, float]:
    """(selling fees, postage, packaging) of a sold line. A sale logged before these were kept has them in one figure, worked
    back from its profit: fees where the site takes any, postage where it does not."""
    if e.sale_fees_gbp is not None or e.sale_postage_gbp is not None:
        return e.sale_fees_gbp or 0.0, e.sale_postage_gbp or 0.0, e.sale_packaging_gbp or 0.0
    if not e.is_sold or e.realized_profit_gbp is None:
        return 0.0, 0.0, 0.0
    total = max(0.0, round(e.gross_sales_gbp - e.capital_gbp - e.realized_profit_gbp, 2))
    return (total, 0.0, 0.0) if e.target_exit_platform in (EBAY_BUSINESS, STOCKX) else (0.0, total, 0.0)

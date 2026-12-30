"""Second-Wave Restock Pinning (zero extra CompsAPI spend).

Winning UK drops (TCG, LEGO, Jellycat, Argos/Smyths clearance) often restock in waves 15 minutes to 48 hours
later when cancelled orders return to stock. Users can 1-tap pin any winning deal (and Sniper Tier hits are
auto-pinned for 72 hours). When a pinned product reappears in Discord or flips back in stock on a watched
page, we immediately alert using the already-known eBay UK sold price — costing zero CompsAPI searches.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select

from app.models import AppSettings, Deal, RestockPin
from app.services.link_checker import unwrap_affiliate
from app.services.one_card import page_of
from app.services.postage import with_postage
from app.services.product_key import product_key
from app.services.research import calculate_uk_roi

logger = logging.getLogger("resell-intel.restock-pins")

PIN_TTL_HOURS = 72
WAVE_COOLDOWN_MINUTES = 10


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def pin_deal(
    session_factory,
    deal_id: str,
    user_id: int,
    *,
    auto: bool = False,
    hours: int = PIN_TTL_HOURS,
    now: datetime | None = None,
) -> RestockPin | None:
    """Pin a winning deal for second-wave restock alerts for ``hours`` (default 72h). Idempotent."""
    ts = now or datetime.now(timezone.utc)
    expires = ts + timedelta(hours=max(1, hours))
    with session_factory() as db:
        deal = db.get(Deal, deal_id)
        if deal is None or (deal.avg_sold_price_gbp or 0.0) <= 0:
            return None
        url = unwrap_affiliate(deal.buy_url or "")
        page = page_of(url)
        pid = page.id if page is not None and not page.passes_on else ""
        pkey = product_key(deal.title or "", url)
        row = db.execute(
            select(RestockPin).where(RestockPin.user_id == user_id, RestockPin.deal_id == deal_id)
        ).scalar_one_or_none()
        if row is None:
            row = RestockPin(
                user_id=user_id,
                deal_id=deal_id,
                product_key=pkey,
                page_id=pid,
                title=(deal.title or "")[:240],
                buy_url=url,
                retailer=(deal.retailer or "")[:80],
                avg_sold_price_gbp=float(deal.avg_sold_price_gbp or 0.0),
                sold_30d_count=deal.sold_30d_count,
                target_buy_gbp=float(deal.buy_price_gbp or 0.0),
                pinned_at=ts,
                expires_at=expires,
                active=True,
                auto_pinned=auto,
            )
            db.add(row)
        else:
            row.active = True
            row.pinned_at = ts
            row.expires_at = max(_aware(row.expires_at) or expires, expires)
            row.avg_sold_price_gbp = float(deal.avg_sold_price_gbp or row.avg_sold_price_gbp)
            row.sold_30d_count = deal.sold_30d_count if deal.sold_30d_count is not None else row.sold_30d_count
            if not auto:
                row.auto_pinned = False
        db.commit()
        db.refresh(row)
        return row


def unpin_deal(session_factory, deal_id: str, user_id: int) -> bool:
    """Deactivate a user's restock pin for ``deal_id``."""
    with session_factory() as db:
        row = db.execute(
            select(RestockPin).where(RestockPin.user_id == user_id, RestockPin.deal_id == deal_id)
        ).scalar_one_or_none()
        if row is None:
            return False
        row.active = False
        db.commit()
        return True


def active_pin_deal_ids(session_factory, user_id: int | None, now: datetime | None = None) -> set[str]:
    """Deal IDs currently pinned (active and unexpired) by ``user_id``."""
    if not user_id:
        return set()
    ts = now or datetime.now(timezone.utc)
    with session_factory() as db:
        rows = db.execute(
            select(RestockPin.deal_id).where(
                RestockPin.user_id == user_id,
                RestockPin.active.is_(True),
                RestockPin.expires_at > ts,
            )
        ).scalars().all()
    return set(rows)


def match_restock_wave(
    session_factory,
    *,
    title: str,
    url: str = "",
    price_gbp: float | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Match an incoming Discord post or watched-page restock against active 72h RestockPins.

    Recomputes profit using the pinned ``avg_sold_price_gbp`` (ZERO extra CompsAPI spend) and enforces
    a 10-minute cooldown per pin to avoid duplicate wave alerts.
    """
    ts = now or datetime.now(timezone.utc)
    clean_url = unwrap_affiliate(url or "")
    page = page_of(clean_url)
    pid = page.id if page is not None and not page.passes_on else ""
    pkey = product_key(title or "", clean_url)
    clauses = []
    if pid:
        clauses.append(RestockPin.page_id == pid)
    if pkey:
        clauses.append(RestockPin.product_key == pkey)
    if clean_url:
        clauses.append(RestockPin.buy_url == clean_url)
    if not clauses:
        return []

    hits: list[dict[str, Any]] = []
    cooldown = timedelta(minutes=WAVE_COOLDOWN_MINUTES)

    with session_factory() as db:
        pins = db.execute(
            select(RestockPin).where(
                RestockPin.active.is_(True),
                RestockPin.expires_at > ts,
                or_(*clauses),
            )
        ).scalars().all()
        for pin in pins:
            last_w = _aware(pin.last_wave_at)
            if last_w is not None and ts - last_w < cooldown:
                continue
            buy = float(price_gbp) if price_gbp and price_gbp > 0 else float(pin.target_buy_gbp or 0.0)
            if buy <= 0 or pin.avg_sold_price_gbp <= 0:
                continue
            rt = db.execute(select(AppSettings).where(AppSettings.user_id == pin.user_id)).scalar_one_or_none()
            sized = with_postage(rt, pin.title, buy) if rt is not None else None
            fee_val = getattr(sized, "platform_fee_pct", None)
            ship_val = getattr(sized, "default_shipping_gbp", None)
            roi_val = getattr(sized, "min_roi_pct", None)
            net_val = getattr(sized, "min_net_profit_gbp", None)
            fee_pct = float(fee_val) if fee_val is not None else 13.0
            ship_gbp = float(ship_val) if ship_val is not None else 4.50
            min_roi = float(roi_val) if roi_val is not None else 25.0
            min_net = float(net_val) if net_val is not None else 15.0
            roi = calculate_uk_roi(
                buy_price_gbp=buy,
                avg_sold_price_gbp=pin.avg_sold_price_gbp,
                fee_pct=fee_pct,
                shipping_gbp=ship_gbp,
                min_roi_pct=min_roi,
                min_net_profit_gbp=min_net,
            )
            if not roi.qualified:
                continue
            pin.waves_alerted = int(pin.waves_alerted or 0) + 1
            pin.last_wave_at = ts
            hits.append({
                "pin_id": pin.id,
                "user_id": pin.user_id,
                "deal_id": pin.deal_id,
                "title": pin.title,
                "buy_url": clean_url or pin.buy_url,
                "retailer": pin.retailer,
                "buy_price_gbp": round(buy, 2),
                "avg_sold_price_gbp": round(pin.avg_sold_price_gbp, 2),
                "net_profit_gbp": round(roi.net_profit_gbp, 2),
                "net_roi_pct": round(roi.net_roi_pct, 1),
                "sold_30d_count": pin.sold_30d_count,
                "wave_number": pin.waves_alerted,
            })
        if hits:
            db.commit()
    return hits

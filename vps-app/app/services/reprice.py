"""One-off: re-price recent deals from their stored sold comps with the realistic-price rule.

Earlier deals were priced on the median of as few as two sales (so £15 + £200 counted as £107.50) and with
no outlier removal. This lowers (never raises) their sold value from the comps already stored, recomputes profit
and qualification, and sends no alerts. Runs once per data directory (a flag file next to version.json).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Deal
from app.services.gems import is_gem
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.price_basis import realistic_price
from app.services.research import calculate_uk_roi

logger = logging.getLogger("resell-intel.reprice")

FLAG_NAME = "reprice_realistic_v2.done"  # v2: every deal, one-sale caps, AI-only deals flagged
AI_ONLY_NOTE = "No sales stored to check this against: AI estimate, check eBay sold before buying."


def reprice_recent(session_factory: sessionmaker[Session], settings: Settings, *, days: int | None = None) -> dict:
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    counts = {"checked": 0, "repriced": 0, "capped_by_one_sale": 0, "no_longer_qualified": 0,
              "bundles_skipped": 0, "ai_only": 0, "ai_only_qualified": 0}
    query = select(Deal)
    if days:
        query = query.where(Deal.ingested_at >= datetime.now(timezone.utc) - timedelta(days=days))
    with session_factory() as db:
        deals = db.execute(query).scalars().all()
        runtimes: dict[int | None, object] = {}
        for deal in deals:
            counts["checked"] += 1
            if json.loads(deal.bundle_items_json or "[]"):
                counts["bundles_skipped"] += 1  # priced item by item; item sales aren't stored
                continue
            prices = [c.price_gbp for c in deal.comps if (c.price_gbp or 0) > 0]
            if not prices:
                counts["ai_only"] += 1
                counts["ai_only_qualified"] += int(bool(deal.qualified))
                if AI_ONLY_NOTE not in (deal.price_basis_note or ""):
                    deal.price_basis_note = f"{deal.price_basis_note or ''} {AI_ONLY_NOTE}".strip()
                continue
            if not deal.buy_price_gbp:
                continue
            if len(prices) == 1:
                value, how = round(prices[0], 2), "Only 1 sale stored, so it caps the estimate."
            else:
                value, how = realistic_price(prices)
            old = deal.avg_sold_price_gbp or 0.0
            if value <= 0 or value >= old - 0.01:
                continue  # only ever lowers a price
            if deal.owner_user_id not in runtimes:
                runtimes[deal.owner_user_id] = snapshot_settings(
                    get_or_create_runtime_settings(db, settings, deal.owner_user_id)
                )
            from app.services.postage import with_postage

            rt = with_postage(runtimes[deal.owner_user_id], deal.title, deal.buy_price_gbp, deal.category)
            roi = calculate_uk_roi(
                buy_price_gbp=deal.buy_price_gbp, avg_sold_price_gbp=value,
                fee_pct=rt.platform_fee_pct, shipping_gbp=rt.default_shipping_gbp,
                min_roi_pct=rt.min_roi_pct, min_net_profit_gbp=rt.min_net_profit_gbp,
            cashback_pct=getattr(rt, "default_cashback_pct", 0.0) or 0.0,
            )
            payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(rt),
                                           cashback_pct=getattr(rt, "default_cashback_pct", 0.0) or 0.0,
                                           vinted_price_gbp=deal.vinted_price_gbp)
            best = payout.best
            was_qualified = deal.qualified
            deal.avg_sold_price_gbp = roi.avg_sold_price_gbp
            deal.fee_pct_used, deal.fee_amount_gbp, deal.shipping_gbp = roi.fee_pct, roi.fee_amount_gbp, roi.shipping_gbp
            deal.net_profit_gbp, deal.net_roi_pct = roi.net_profit_gbp, roi.net_roi_pct
            deal.qualified, deal.disqualification_reason = roi.qualified, roi.disqualification_reason
            deal.payout_matrix_json = json.dumps(payout.rows_as_dicts())
            deal.best_exit_platform = best.platform if best else ""
            deal.best_exit_net_gbp = best.net_profit_gbp if best else None
            deal.best_exit_roi_pct = best.roi_pct if best else None
            deal.price_basis_note = (
                (deal.price_basis_note or "")
                + f" Re-priced from £{old:.2f} to £{value:.2f} on the stored sales."
                + (f" {how}" if how else "")
            ).strip()
            deal.is_gem = is_gem(deal)
            counts["repriced"] += 1
            counts["capped_by_one_sale"] += int(len(prices) == 1)
            if was_qualified and not deal.qualified:
                counts["no_longer_qualified"] += 1
        db.commit()
    logger.info("Re-priced recent deals: %s", counts)
    return counts


def reprice_once(session_factory: sessionmaker[Session], settings: Settings) -> dict | None:
    """Run reprice_recent once per data directory; returns the counts, or None if it already ran."""
    flag = Path(settings.version_file_path).with_name(FLAG_NAME)
    if flag.exists():
        try:
            return json.loads(flag.read_text() or "null")
        except (OSError, ValueError):
            return None
    counts = reprice_recent(session_factory, settings)
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(json.dumps({**counts, "at": datetime.now(timezone.utc).isoformat()}))
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts


HIDE_FLAG = "hide_second_hand_v1.done"


def hide_second_hand(session_factory: sessionmaker[Session]) -> dict:
    """Brand-new stock only: move second-hand deals still on the board (Vinted/Depop, used items) to Passed."""
    from app.services.normalizer import is_second_hand

    counts = {"checked": 0, "hidden": 0}
    with session_factory() as db:
        for deal in db.execute(select(Deal).where(Deal.status == "new")).scalars():
            counts["checked"] += 1
            items = json.loads(deal.bundle_items_json or "[]")
            conditions = " ".join(str(i.get("condition") or "") for i in items if isinstance(i, dict))
            if deal.source_platform != "facebook_marketplace" and (
                deal.source_platform == "vinted" or is_second_hand(f"{deal.title} {conditions}", [deal.buy_url or ""])
            ):
                deal.status = "passed"
                counts["hidden"] += 1
        db.commit()
    logger.info("Hid second-hand deals: %s", counts)
    return counts


def hide_second_hand_once(session_factory: sessionmaker[Session], settings: Settings) -> dict | None:
    flag = Path(settings.version_file_path).with_name(HIDE_FLAG)
    if flag.exists():
        try:
            return json.loads(flag.read_text() or "null")
        except (OSError, ValueError):
            return None
    counts = hide_second_hand(session_factory)
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(json.dumps({**counts, "at": datetime.now(timezone.utc).isoformat()}))
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts



TRACKER_FLAG = "hide_ebay_tracker_v1.done"


def hide_ebay_tracker(session_factory: sessionmaker[Session]) -> dict:
    """eBay tracker posts (a sale on eBay, retail price quoted) are not buyable: move open ones to Passed and drop
    them from the Claude backlog."""
    from app.models import BacklogLead
    from app.services.normalizer import is_ebay_tracker_post

    counts = {"checked": 0, "hidden": 0, "backlog_dropped": 0}
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        for deal in db.execute(select(Deal).where(Deal.status == "new")).scalars():
            counts["checked"] += 1
            text = f"{deal.title} {deal.retailer} {(deal.raw_text or '')[:1500]}"
            if is_ebay_tracker_post(text, [deal.buy_url or ""], deal.channel_name or "") or \
                    "tracker post" in (deal.retailer or "").lower():
                deal.status = "passed"
                counts["hidden"] += 1
        for row in db.execute(select(BacklogLead).where(BacklogLead.status == "pending")).scalars():
            if is_ebay_tracker_post(f"{row.search_query} {row.raw_text[:1500]}", [row.buy_url or ""], row.channel_name):
                row.status, row.resolved_at, row.note = "expired", now, "eBay tracker post: nothing to buy"
                counts["backlog_dropped"] += 1
        db.commit()
    logger.info("Hid eBay tracker deals: %s", counts)
    return counts


def hide_ebay_tracker_once(session_factory: sessionmaker[Session], settings: Settings) -> dict | None:
    flag = Path(settings.version_file_path).with_name(TRACKER_FLAG)
    if flag.exists():
        try:
            return json.loads(flag.read_text() or "null")
        except (OSError, ValueError):
            return None
    counts = hide_ebay_tracker(session_factory)
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(json.dumps({**counts, "at": datetime.now(timezone.utc).isoformat()}))
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts


SWEEP_FLAG = "sweep_feed_v2.done"  # v2 also hides bulky items


def sweep_feed(session_factory: sessionmaker[Session]) -> dict:
    """Re-check every open shared deal with today's rules. Second-hand, single cards and eBay tracker posts go to
    Passed. A Buy link that points at an eBay/Vinted listing is swapped for the shop link in the post when there is
    one, and the deal is hidden when there is not (it was price data, not something to buy)."""
    from app.services.monitor_embed import first_shop_url, is_ebay_item_url, is_shop_url, retailer_name
    from app.services.normalizer import is_ebay_tracker_post, is_second_hand, is_single_card

    from app.services.prefilter import is_bulky

    counts = {"checked": 0, "second_hand": 0, "single_card": 0, "tracker": 0, "bulky": 0, "listing_link": 0, "fixed_link": 0}
    with session_factory() as db:
        deals = db.execute(select(Deal).where(Deal.status == "new", Deal.owner_user_id.is_(None))).scalars()
        for deal in deals:
            counts["checked"] += 1
            raw = (deal.raw_text or "")[:4000]
            items = json.loads(deal.bundle_items_json or "[]")
            conditions = " ".join(str(i.get("condition") or "") for i in items if isinstance(i, dict))
            buy = deal.buy_url or ""
            reason = None
            if deal.source_platform != "facebook_marketplace" and (
                deal.source_platform == "vinted" or is_second_hand(f"{deal.title} {conditions}", [buy])
            ):
                reason = "second_hand"
            elif is_single_card(deal.title or "", [buy]):
                reason = "single_card"
            elif is_ebay_tracker_post(f"{deal.title} {deal.retailer} {raw[:1500]}", [buy], deal.channel_name or "") \
                    or "tracker post" in (deal.retailer or "").lower():
                reason = "tracker"
            elif is_bulky(deal.title or ""):
                reason = "bulky"
            elif buy and not is_shop_url(buy) and not is_ebay_item_url(buy):
                shop = first_shop_url(raw)
                if shop:
                    deal.buy_url, deal.retailer = shop, retailer_name(shop)
                    counts["fixed_link"] += 1
                else:
                    reason = "listing_link"
            if reason:
                deal.status = "passed"
                counts[reason] += 1
        db.commit()
    counts["hidden"] = sum(counts[k] for k in ("second_hand", "single_card", "tracker", "bulky", "listing_link"))
    logger.info("Swept the feed: %s", counts)
    return counts


def sweep_feed_once(session_factory: sessionmaker[Session], settings: Settings) -> dict | None:
    flag = Path(settings.version_file_path).with_name(SWEEP_FLAG)
    if flag.exists():
        try:
            return json.loads(flag.read_text() or "null")
        except (OSError, ValueError):
            return None
    counts = sweep_feed(session_factory)
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(json.dumps({**counts, "at": datetime.now(timezone.utc).isoformat()}))
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts


# Buy links found dead by hand (each returned 404 from outside; the shop refuses the VPS's own checks with HTTP 429).
REPORTED_DEAD_FLAG = "reported_dead_v1.done"
REPORTED_DEAD_URLS = (
    "https://www.character.com/products/pokemon-collector-cards-figure-collection-mewtwo-30th-celebration",
    "https://www.character.com/products/pokemon-collector-cards-figure-collection-mew-30th-celebration",
    "https://www.character.com/products/pokemon-tcg-30th-celebration-binder-collection",
    "https://www.character.com/products/pokemon-tcg-30th-celebration-ultra-premium-collection-day-collection",
)


def hide_reported_dead(session_factory: sessionmaker[Session], settings: Settings, urls=REPORTED_DEAD_URLS) -> dict:
    """Retire deals whose Buy link is on the list: moved to another shop when one had it, else marked gone."""
    from app.services.dead_links import retire
    from app.services.worker import get_or_create_runtime_settings

    wanted = {u.split("?")[0].rstrip("/") for u in urls}
    counts = {"moved": 0, "gone": 0}
    with session_factory() as db:
        runtime = get_or_create_runtime_settings(db, settings)
        for deal in db.execute(select(Deal).where(Deal.buy_url != "")).scalars():
            if (deal.buy_url or "").split("?")[0].rstrip("/") in wanted and deal.link_status not in ("sold", "expired"):
                counts[retire(deal, "page not found (HTTP 404, checked by hand)", runtime)] += 1
        db.commit()
    logger.info("Reported dead links: %s", counts)
    return counts


def hide_reported_dead_once(session_factory: sessionmaker[Session], settings: Settings) -> dict | None:
    flag = Path(settings.version_file_path).with_name(REPORTED_DEAD_FLAG)
    if flag.exists():
        try:
            return json.loads(flag.read_text() or "null")
        except (OSError, ValueError):
            return None
    counts = hide_reported_dead(session_factory, settings)
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(json.dumps({**counts, "at": datetime.now(timezone.utc).isoformat()}))
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts


def hide_unbranded(session_factory: sessionmaker[Session]) -> int:
    """Take deals priced from other makers' products off the feed (see monitor_embed.is_unbranded). Safe to repeat."""
    from app.services.monitor_embed import is_unbranded

    with session_factory() as db:
        found = [d for d in db.execute(select(Deal).where(Deal.status == "new", Deal.raw_text.contains("In-House"))).scalars()
                 if is_unbranded(d.raw_text)]
        for deal in found:
            deal.status = "passed"
        db.commit()
    if found:
        logger.info("Hid %d unbranded deals", len(found))
    return len(found)


BRANDLESS_FLAG = "brandless_v1.done"


def recheck_brandless(session_factory: sessionmaker[Session]) -> dict:
    """Quick checks of House of Resell posts made before the maker's name was part of the search (23 Dec): a Frasers "Men's Long
    Sleeve Medium Puffer Jacket" was valued on any maker's jackets. Those whose own sold listings do not bear the price out are
    marked unproven. Deals priced by Claude or from the release radar, and ones the user has acted on, are left alone. It spends
    no searches."""
    from app.services.monitor_embed import IN_HOUSE, branded_title, names_brand, post_brand, sold_as
    from app.services.model_check import model_numbers
    from app.services.price_basis import realistic_price

    counts = {"checked": 0, "unproven": 0}
    with session_factory() as db:
        for deal in db.execute(select(Deal).where(Deal.qualified.is_(True), Deal.status == "new", Deal.raw_text.contains(IN_HOUSE),
                                                  Deal.model_used.startswith("eBay UK sold listings"))).scalars():
            brand = post_brand(deal.raw_text)
            if deal.owner_user_id is not None or deal.bundle_items or not deal.comps or not brand or names_brand(deal.title, brand) \
                    or model_numbers(deal.title):
                continue
            counts["checked"] += 1
            sales = [c.price_gbp for c in deal.comps if sold_as(c.title, brand)]
            agree = len(sales) >= 3 or (len(sales) == 2 and max(sales) <= min(sales) * 1.25)
            if agree and realistic_price(sales)[0] >= deal.avg_sold_price_gbp * 0.85:
                deal.title = branded_title(deal.title, brand)[:300]
                continue
            deal.qualified, deal.is_gem = False, False
            deal.disqualification_reason = f"Only {len(sales)} of the {len(deal.comps)} sold listings it was priced from are " \
                f"{brand}'s, so its value isn't proven." if not agree else f"{brand}'s own sales are lower than the price it was given."
            counts["unproven"] += 1
        db.commit()
    return counts


def recheck_brandless_once(session_factory: sessionmaker[Session], settings: Settings) -> dict | None:
    flag = Path(settings.version_file_path).with_name(BRANDLESS_FLAG)
    if flag.exists():
        try:
            return json.loads(flag.read_text() or "null")
        except (OSError, ValueError):
            return None
    counts = recheck_brandless(session_factory)
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(json.dumps({**counts, "at": datetime.now(timezone.utc).isoformat()}))
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts


# v2: card games have one spelling. v3: services/seller_words.py. v4: a signed copy or 50ml has a key of its own (services/edition_guard.py)
# v5: a Pokémon set without its code, big disks and Citizen watches by their short names (26 Dec 2026)
# v6: Insta360 cameras by their name (30 Dec 2026)
KEYS_FLAG = "product_keys_v6.done"  # raise it whenever product_key() names a product differently
KEYS_LOOKED_AT = 400  # of the newest stored prices, at each start: after a roll-back the flag is there, and the older version wrote names of its own


def _names_told(db: Session, rows: list) -> dict[int, str]:
    """The app's own watch entries whose post named the size, storage or console in a field: entry id -> the name its deal would get today.

    An entry from before that is called "Google Pixel 10 Pro", and the next post of the 256GB one is looked up as "Google Pixel 10 Pro 256GB".
    Its deal is still there with the whole post. Where deals of one name say different things, or some say nothing, the entry's own page counts.
    Only when sales of just this one fetched what the entry promises: a tester whose post was priced as the full bottle stays silent."""
    from app.schemas import SoldCompItem
    from app.services.product_key import plain_title
    from app.services.said_elsewhere import told_title
    from app.services.same_item import is_same_item

    told: dict[str, list[tuple[Deal, str]]] = {}
    for deal in db.execute(select(Deal).where(Deal.title.in_({r.note for r in rows if r.note}), Deal.owner_user_id.is_(None))).scalars():
        name = plain_title(told_title(deal.raw_text or ""))
        told.setdefault(deal.title, []).append((deal, name if name.startswith(f"{deal.title} ") else deal.title))
    out = {}
    for row in rows:
        named = told.get(row.note, [])
        named = [(deal, name) for deal, name in named if name != row.note and deal.buy_url and deal.buy_url == row.last_hit_url] or named
        if len({name for _, name in named}) != 1 or (name := named[0][1]) == row.note:
            continue
        paid = [c.price_gbp for deal, _ in named for c in deal.comps if is_same_item(name, SoldCompItem(title=c.title, price_gbp=c.price_gbp, condition=c.condition or ""))]
        if len(paid) > 1 and median(paid) >= (row.value_gbp or 0) * 0.95:
            out[row.id] = name[:200]
    return out


def rekey_products(session_factory: sessionmaker[Session], settings: Settings) -> dict:
    """What was stored under a product's old name gets the new one, or the watchlist, the other shops' prices and "not for 30 days" miss it."""
    from app.models import PricePoint, WatchItem
    from app.services.auto_watch import _model_name
    from app.services.mutes import rename_keys
    from app.services.product_key import product_key

    counts = {"watched": 0, "prices": 0, "muted": 0}
    flag = Path(settings.version_file_path).with_name(KEYS_FLAG)
    with session_factory() as db:
        rows = db.execute(select(WatchItem).where(or_(*(WatchItem.product_key.startswith(kind) for kind in ("name:", "model:"))))).scalars().all()
        held = {(r.user_id, r.product_key) for r in rows}
        told = _names_told(db, rows)
        for row in rows:
            if (name := told.get(row.id)) and (key := product_key(name)) and (row.user_id, key) not in held:
                row.note, row.term = name, name if row.kind == "product" else _model_name(key.partition(":")[2])
            new = product_key(row.term if row.kind == "product" else row.note)
            if new and new != row.product_key and (row.user_id, new) not in held:  # never two entries for one product
                row.product_key = new
                held.add((row.user_id, new))
                counts["watched"] += 1
        counts["muted"] = rename_keys(db)
        named = or_(*(PricePoint.product_key.startswith(kind) for kind in ("name:", "model:")))
        newest = db.execute(select(PricePoint.title, PricePoint.product_key).where(named).order_by(PricePoint.id.desc()).limit(KEYS_LOOKED_AT)).all()
        if not flag.exists() or any(product_key(title) != known for title, known in set(map(tuple, newest)) if len(title) < 300):
            # worked out again a few at a time, by PriceHistory.fill_in_keys
            counts["prices"] = db.execute(update(PricePoint).where(named).values(product_key=None)).rowcount
        db.commit()
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts


POSTAGE_FLAG = "postage_by_size_v2.done"  # v2: games are letters; Pokémon tins, decks and LEGO are parcels


def reprice_postage(session_factory: sessionmaker[Session], settings: Settings) -> dict:
    """Open deals re-worked with postage sized to the item (they were priced with one flat parcel rate)."""
    from app.services.postage import with_postage
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    counts = {"checked": 0, "changed": 0, "now_qualified": 0, "now_disqualified": 0}
    runtimes: dict = {}
    with session_factory() as db:
        deals = db.execute(select(Deal).where(Deal.status == "new", Deal.avg_sold_price_gbp > 0,
                                              Deal.buy_price_gbp > 0)).scalars()
        for deal in deals:
            if deal.bundle_items:
                continue  # bundles have their own per-item postage
            counts["checked"] += 1
            if deal.owner_user_id not in runtimes:
                runtimes[deal.owner_user_id] = snapshot_settings(
                    get_or_create_runtime_settings(db, settings, deal.owner_user_id))
            rt = with_postage(runtimes[deal.owner_user_id], deal.title, deal.buy_price_gbp, deal.category)
            if abs(float(rt.default_shipping_gbp) - float(deal.shipping_gbp or 0)) < 0.01:
                continue
            cashback_pct = getattr(rt, "default_cashback_pct", 0.0) or 0.0
            roi = calculate_uk_roi(
                buy_price_gbp=deal.buy_price_gbp, avg_sold_price_gbp=deal.avg_sold_price_gbp,
                fee_pct=rt.platform_fee_pct, shipping_gbp=rt.default_shipping_gbp,
                min_roi_pct=rt.min_roi_pct, min_net_profit_gbp=rt.min_net_profit_gbp, cashback_pct=cashback_pct,
            )
            payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(rt),
                                           cashback_pct=cashback_pct, vinted_price_gbp=deal.vinted_price_gbp)
            best = payout.best
            if roi.qualified and not deal.qualified:
                counts["now_qualified"] += 1
            elif deal.qualified and not roi.qualified:
                counts["now_disqualified"] += 1
            deal.shipping_gbp, deal.fee_amount_gbp = roi.shipping_gbp, roi.fee_amount_gbp
            deal.net_profit_gbp, deal.net_roi_pct, deal.qualified = roi.net_profit_gbp, roi.net_roi_pct, roi.qualified
            deal.cashback_gbp, deal.disqualification_reason = roi.cashback_gbp, roi.disqualification_reason
            deal.payout_matrix_json = json.dumps(payout.rows_as_dicts())
            deal.best_exit_platform = best.platform if best else ""
            deal.best_exit_net_gbp = best.net_profit_gbp if best else None
            deal.best_exit_roi_pct = best.roi_pct if best else None
            deal.is_gem = is_gem(deal)
            counts["changed"] += 1
        db.commit()
    logger.info("Postage by size: %s", counts)
    return counts


def reprice_postage_once(session_factory: sessionmaker[Session], settings: Settings) -> dict | None:
    flag = Path(settings.version_file_path).with_name(POSTAGE_FLAG)
    if flag.exists():
        try:
            return json.loads(flag.read_text() or "null")
        except (OSError, ValueError):
            return None
    counts = reprice_postage(session_factory, settings)
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(json.dumps({**counts, "at": datetime.now(timezone.utc).isoformat()}))
    except OSError as exc:
        logger.warning("Could not write %s: %s", flag, exc)
    return counts


def drop_stockx_exit(session_factory: sessionmaker[Session]) -> int:
    """Stored deals whose best route was StockX at eBay's price: moved to their best real route. Safe to repeat."""
    from app.services.payouts import STOCKX

    with session_factory() as db:
        deals = db.execute(select(Deal).where(Deal.best_exit_platform == STOCKX)).scalars().all()
        for deal in deals:
            try:
                rows = [r for r in json.loads(deal.payout_matrix_json or "[]") if r.get("platform") != STOCKX]
            except ValueError:
                rows = []
            best = max(rows, key=lambda r: r.get("net_profit_gbp") or 0, default=None)
            for row in rows:
                row["is_best"] = row is best
            deal.payout_matrix_json = json.dumps(rows)
            deal.best_exit_platform = best["platform"] if best else ""
            deal.best_exit_net_gbp = best["net_profit_gbp"] if best else None
            deal.best_exit_roi_pct = best["roi_pct"] if best else None
        db.commit()
    return len(deals)

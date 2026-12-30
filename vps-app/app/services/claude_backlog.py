"""Claude as the backup valuer while Gemini's daily allowance is used up.

While the AI budget is paused, a lead that still looks profitable on free eBay sold prices is kept here instead of
being dropped. Claude's hourly scheduled run reads them (GET /api/backlog), researches sold prices itself and writes
its valuations as JSON into a GitHub issue. The app polls that issue (no key needed: only repository collaborators
can edit it) and turns each valuation into a normal deal, with the same profit maths and alerts as a Gemini one.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import BacklogLead, Deal, SeenLead
from app.schemas import ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services.alert_speed import parse_posted
from app.services.lanes import DIGITAL, has_edge, never_worth
from app.services.links import marketplace_from_url
from app.services.monitor_embed import first_shop_url, is_shop_url
from app.services.normalizer import is_excluded_category, is_second_hand, is_single_card, is_unsealed_lego
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.price_basis import AI_FOUND, VERIFIED, classify_single, realistic_of, verified_median
from app.services.release_radar import feed_payload
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi
from app.services.said_elsewhere import contradicts_itself, told_title

logger = logging.getLogger("resell-intel.backlog")

MAX_VALUATIONS = 40
MAX_COMPS = 12
MAX_FINDS = 25
HUNT_DEDUP_DAYS = 7
HUNT_CHANNEL = "Claude LEGO hunt"


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _num(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _url(value: Any) -> str:
    text = str(value or "").strip()
    return text[:2000] if text.startswith(("https://", "http://")) else ""


# Things Claude can't flip at a profit: not worth a valuation slot.
_JUNK_RE = re.compile(
    r"\b(?:blu-?ray|dvd|audio\s+cd|cd\s+album|paperback|hardback|hardcover|kindle\s+edition|audiobook|"
    r"phone\s+case|screen\s+protector|(?:usb|hdmi|lightning|charging|charger)\s+cable|ink\s+cartridges?|toner|"
    r"supplements?|vitamins?|protein\s+powder|capsules|refills?|multipack\s+of|pack\s+of\s+\d{2,}|"
    r"serum|moisturi[sz]er|cleanser|shampoo|conditioner|body\s+wash|shower\s+gel|deodorant|lip\s+(?:oil|balm|gloss)|"
    r"mascara|foundation|concealer|eau\s+de\s+(?:parfum|toilette)|aftershave|fragrance|perfume|toothpaste|"
    r"nappies|wipes|detergent|washing\s+pods|dishwasher\s+tablets|frying\s+pan|saucepan|wok|baking\s+tray|"
    r"tea\s+towels?|pillowcases?|duvet\s+cover|socks|boxers|briefs)\b",
    re.IGNORECASE,
)
_KEEP_RE = re.compile(r"\bsteelbook\b|\blimited[\s-]+edition\b|\bcollector'?s[\s-]+edition\b|\bgift\s+set\b|"
                      r"\badvent\s+calendar\b|\bdyson\b|\ble\s+creuset\b", re.IGNORECASE)
# Brands and lines that reliably resell in the UK.
_BRAND_RE = re.compile(
    r"\b(?:lego|pok[eé]mon|etb|elite\s+trainer|booster|topps|panini|bowman|upper\s+deck|hobby\s+box|one\s+piece|lorcana|riftbound|yu-?gi-?oh|nintendo|switch|playstation|ps5|xbox|apple|ipad|airpods|"
    r"macbook|dyson|ninja|shark|sony|bose|jbl|beats|samsung|garmin|gopro|dji|meta\s+quest|jellycat|stanley|funko|"
    r"hot\s+wheels|warhammer|games\s+workshop|squishmallows?|sylvanian|barbie|nerf|kitchenaid|de'?longhi|"
    r"pop\s?mart|labubu|skull\s?panda|black\s+library|horus\s+heresy|age\s+of\s+sigmar|oral[\s-]?b|ghd|"
    # the coffee machines, not Jo Malone's "Wood Sage & Sea Salt" or a sage green rug
    r"sage(?=.*\b(?:coffee|espresso|barista|bambino|oracle|precision|grinder|kettle|toaster|oven|blender|smart|mixer|juicer|machine)\b)|smeg|le\s+creuset|ralph\s+lauren|north\s+face|arc'?teryx|patagonia|barbour|stone\s+island)\b",
    re.IGNORECASE,
)
_DISCOUNT_RE = re.compile(r"\b(?:discount|off)\D{0,4}(\d{2})(?:\.\d+)?\s*%|(\d{2})(?:\.\d+)?\s*%\s*off", re.IGNORECASE)


TIDIED = "not worth the hourly check"


_NAMED_RE = re.compile(r"\bTitle:\s*([^\n]+)", re.IGNORECASE)


def _title_of(text: str) -> str:
    """The product's name in a post: its title line, or else how the post starts."""
    named = _NAMED_RE.search(text or "")
    return (named[1] if named else (text or "").strip().split("\n")[0])[:300].replace("’", "'")


def is_backlog_junk(text: str, price: float | None = None) -> bool:
    """Media, consumables and accessories rarely flip: don't spend a Claude valuation on them. Only the product's name counts: a Shark
    CryoGlow mask is no serum because its blurb says "use with your serum", and a signed hardback is not any hardback."""
    from app.services.prefilter import is_bulky

    title = _title_of(text)
    if is_bulky(title) or never_worth(title, price):
        return True
    return bool(_JUNK_RE.search(title)) and not (_KEEP_RE.search(title) or has_edge(title))


def lead_priority(channel: str, text: str, buy_price: float | None, proven: bool = False) -> int:
    """Higher = valued first: proven/focus channel, a brand that resells, a deep discount, a sensible price."""
    score = 3 if proven else 0
    if _BRAND_RE.search(text or "") or has_edge(_title_of(text)):
        score += 2
    m = _DISCOUNT_RE.search(text or "")
    if m and int(m.group(1) or m.group(2)) >= 50:
        score += 1
    if buy_price and 20 <= buy_price <= 800:
        score += 1
    return score


class ClaudeBacklog:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        *,
        ai_paused: Callable[[], bool] = lambda: False,
        is_proven: Callable[[str], bool] = lambda _name: False,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.ai_paused = ai_paused
        self.is_proven = is_proven
        self.junk_skipped = 0
        self.low_value_skipped = 0
        self._task: asyncio.Task | None = None
        self.market_check = self.watchlist = self.auto_watch = None  # set by create_app
        self.feed: dict[str, Any] = {"etag": "", "updated_at": "", "checked_at": None, "imported_at": None, "error": ""}
        # Daily Claude LEGO hunt: its own GitHub issue of {"finds": [...]} (sealed sets on sale at UK retailers)
        self.hunt_feed: dict[str, Any] = {"etag": "", "updated_at": "", "checked_at": None, "imported_at": None,
                                          "error": "", "last_result": None}

    # ---- backlog -------------------------------------------------------------------------------------------
    def taken(self, lead: NormalizedLead) -> bool:
        """Another channel's post of this offer went to the paid check in the meantime."""
        with self.session_factory() as db:
            return db.execute(select(SeenLead.id).where(
                SeenLead.dedup_hash.in_([lead.dedup_hash, *lead.extra_hashes]), SeenLead.channel_name != lead.channel_name,
                SeenLead.created_at >= datetime.now(timezone.utc) - timedelta(hours=24)).limit(1)).first() is not None

    def offer(self, lead: NormalizedLead, *, buy_price: float, query: str, est_profit: float | None) -> bool:
        """Keep a lead for Claude. False if it is already waiting or the backlog is full.

        est_profit is the free eBay screen's estimate, or None when eBay couldn't be read ("unscreened").
        Screened leads always outrank unscreened ones; among unscreened, the newest are kept.
        """
        if not self.settings.backlog_enabled:
            return False
        if is_backlog_junk(f"{query} {(lead.unified_text or '')[:600]}", buy_price) or contradicts_itself(lead.unified_text or "") \
                or never_worth(told_title(lead.unified_text or ""), buy_price) == DIGITAL:  # (says the shop's name)
            self.junk_skipped += 1
            return False
        if est_profit is None and self._priority(lead.channel_name, query, lead.unified_text or "", buy_price) < self.settings.backlog_min_priority:
            self.low_value_skipped += 1  # the hourly check is only for the few that could really be worth it
            return False
        self.expire()
        with self.session_factory() as db:
            exists = db.execute(  # waiting, or turned down today at this price or a lower one (another channel posts it again)
                select(BacklogLead.id).where(BacklogLead.dedup_hash == lead.dedup_hash[:64], or_(BacklogLead.status == "pending", and_(
                    BacklogLead.status == "skipped", BacklogLead.resolved_at >= datetime.now(timezone.utc) - timedelta(hours=24),
                    BacklogLead.buy_price_gbp <= round(buy_price, 2))))
            ).first()
            if exists:
                return False
            pending = db.execute(select(BacklogLead.id).where(BacklogLead.status == "pending")).all()
            if len(pending) >= max(self.settings.backlog_max_pending, 0):
                # full: make room only if this one ranks above the weakest waiting lead
                # (SQLite sorts NULL first ascending, so unscreened leads, oldest first, are the weakest)
                weakest = db.execute(
                    select(BacklogLead).where(BacklogLead.status == "pending")
                    .order_by(BacklogLead.est_profit_gbp.asc(), BacklogLead.created_at.asc()).limit(1)
                ).scalar_one_or_none()
                if weakest is None:
                    return False
                if weakest.est_profit_gbp is not None and (est_profit is None or weakest.est_profit_gbp >= est_profit):
                    return False
                weakest.status, weakest.resolved_at, weakest.note = "expired", datetime.now(timezone.utc), "backlog full"
            db.add(BacklogLead(
                dedup_hash=lead.dedup_hash[:64],
                guild_name=lead.guild_name[:160],
                channel_name=lead.channel_name[:160],
                channel_id=lead.channel_id[:64],
                raw_text=(lead.unified_text or "")[:4000],
                buy_url=_url(first_shop_url(lead.unified_text or "", list(lead.urls or []))
                             or lead.canonical_url or (lead.urls[0] if lead.urls else "")),
                image_url=_url(lead.image_urls[0] if lead.image_urls else ""),
                search_query=query[:200],
                buy_price_gbp=round(buy_price, 2),
                est_profit_gbp=round(est_profit, 2) if est_profit is not None else None,
                posted_at=parse_posted(lead.timestamp),
            ))
            db.commit()
        return True

    def _priority(self, channel: str, query: str, text: str, buy_price: float | None) -> int:
        try:
            proven = bool(self.is_proven(channel))
        except Exception:
            proven = False
        return lead_priority(channel, f"{query} {text[:800]}", buy_price, proven)

    def tidy(self) -> int:
        """Clear waiting posts that today's rules would not have kept (shoes, weak-channel clothes, low value)."""
        cleared = 0
        with self.session_factory() as db:
            for r in db.execute(select(BacklogLead).where(
                    BacklogLead.status == "pending", BacklogLead.guild_name != "Claude", BacklogLead.est_profit_gbp.is_(None))).scalars():
                text, urls = r.raw_text or "", [r.buy_url] if r.buy_url else []
                if is_excluded_category(text, urls, r.channel_name) or self._priority(r.channel_name, r.search_query, text, r.buy_price_gbp) < self.settings.backlog_min_priority:
                    r.status, r.resolved_at, r.note = "skipped", datetime.now(timezone.utc), TIDIED
                    cleared += 1
            db.commit()
        return cleared

    def expire(self) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(self.settings.backlog_expire_hours, 1))
        with self.session_factory() as db:
            res = db.execute(
                update(BacklogLead)
                .where(BacklogLead.status == "pending", BacklogLead.created_at < cutoff)
                .values(status="expired", resolved_at=datetime.now(timezone.utc), note="not valued in time")
            )
            db.commit()
            return res.rowcount or 0

    def pending(self, limit: int = 25) -> list[dict[str, Any]]:
        """Waiting leads, best first: screened profit, then priority (proven channel, brand, discount, price), newest."""
        self.expire()
        with self.session_factory() as db:
            rows = db.execute(select(BacklogLead).where(BacklogLead.status == "pending")).scalars().all()
            proven: dict[str, bool] = {}

            def prio(r: BacklogLead) -> int:
                if r.channel_name not in proven:
                    try:
                        proven[r.channel_name] = bool(self.is_proven(r.channel_name))
                    except Exception:
                        proven[r.channel_name] = False
                return lead_priority(r.channel_name, f"{r.search_query} {r.raw_text[:800]}", r.buy_price_gbp,
                                     proven[r.channel_name])

            ranked = sorted(
                ((r, prio(r)) for r in rows),
                key=lambda rp: (rp[0].est_profit_gbp is not None, rp[0].est_profit_gbp or 0.0, rp[1],
                                _aware(rp[0].created_at)),
                reverse=True,
            )[: max(1, min(limit, 100))]
            return [
                {
                    "id": r.id,
                    "channel": r.channel_name,
                    "text": r.raw_text[:800],
                    "buy_url": r.buy_url,
                    "search_query": r.search_query,
                    "buy_price_gbp": r.buy_price_gbp,
                    "est_profit_gbp": r.est_profit_gbp,
                    "screened": r.est_profit_gbp is not None,  # False: eBay couldn't be read, research it fully
                    "priority": p,
                    "seen_at": _aware(r.created_at).isoformat(),
                }
                for r, p in ranked
            ]

    def _analysis(
        self, row: BacklogLead, v: dict, runtime, *, model_used: str = "Claude (hourly catch-up while Gemini was paused)",
    ) -> LeadAnalysis | None:
        buy = _num(v.get("buy_price_gbp")) or row.buy_price_gbp
        avg = _num(v.get("avg_sold_price_gbp"))
        title = str(v.get("title") or row.search_query).strip()
        if not buy or not avg or not title:
            return None
        if is_unsealed_lego(f"{title} {v.get('condition') or ''}"):
            return None  # only sealed LEGO is tracked
        if is_second_hand(f"{title} {v.get('condition') or ''}", [str(v.get("buy_url") or row.buy_url or "")]):
            return None  # brand-new stock only
        if is_single_card(f"{title} {row.search_query} {v.get('condition') or ''}",
                          [str(v.get("buy_url") or row.buy_url or "")]):
            return None  # no single cards (sealed TCG is fine)
        # Buy Now must be a shop page: Claude's link if it is one, else the one stored from the post
        links = [u for u in (_url(v.get("buy_url")), row.buy_url, first_shop_url(row.raw_text or "")) if u]
        buy_url = next((u for u in links if is_shop_url(u)), "")
        if links and not buy_url:
            return None  # only an eBay/Vinted listing: nothing to buy at this price (no link at all = in-store)
        comps = []
        for c in (v.get("comps") or [])[:MAX_COMPS]:
            if not isinstance(c, dict) or not _num(c.get("price_gbp")):
                continue
            comps.append(SoldCompItem(
                marketplace=marketplace_from_url(_url(c.get("url")), str(c.get("marketplace") or "eBay UK"))[:40],
                sold_date=str(c.get("sold_date") or "Recent")[:40],
                condition=str(c.get("condition") or "New")[:40],
                price_gbp=round(float(c["price_gbp"]), 2),
                title=str(c.get("title") or "")[:300],
                url=_url(c.get("url")),
            ))
        from app.services.edition_guard import by_name, lanes_of, one_kind, other_edition, undecided
        from app.services.lanes import is_worn
        from app.services.postage import with_postage
        from app.services.product_key import plain_title
        from app.services.product_memory import post_title
        from app.services.said_elsewhere import other_height, told_height, told_title
        from app.services.same_item import agreeing, is_same_item

        if contradicts_itself(row.raw_text or ""):
            logger.info("Claude's valuation of %s left out: the post says two things about what it sells", title[:80])
            return None
        # The signed copy's sales say nothing about the ordinary one, whoever found them. The shop's own title decides, not Claude's
        shop_title = plain_title(told_title(row.raw_text or "") or post_title(row.raw_text or "")) or row.search_query or title
        height = told_height(shop_title, row.raw_text or "")
        worn = is_worn(shop_title)  # "Jordan 4 White Cement" is not to be valued from "Travis Scott x Jordan 4"
        same = [c for c in comps if not other_edition(shop_title, c.title) and not other_height(height, c.title) and (not (worn or by_name(shop_title, c.title)) or is_same_item(shop_title, c))]
        if worn:
            same = agreeing(shop_title, same)  # the same choice as the quick check makes: no mixture of two releases, or of ten seasons
        same = one_kind(shop_title, same, comps)  # ("Throne of Glass Box Set", and all but one of its sales are of the hardback one)
        needed = 2 if len(same) < len(comps) or worn or lanes_of(shop_title) else 0  # in the resell lanes a stated average alone is no proof
        if other_edition(shop_title, title) or len(same) < needed or undecided(shop_title, [c.title for c in same]):
            logger.info("Claude's valuation of %s left out: it is about another edition (%d of %d sales fit)", shop_title[:80], len(same), len(comps))
            return None
        comps, found = same, comps

        runtime = with_postage(runtime, title, buy)  # postage sized to the item
        real_median, _ = verified_median(comps)
        if real_median is not None:
            avg = real_median  # sales the user can open beat a stated average
        elif comps:
            avg = min(avg, realistic_of(comps)[0] or avg)  # never above its own sales
        if worn:
            from app.services.monitor_embed import read_monitor_post
            from app.services.prefilter import old_price
            from app.services.streetwear import of_an_older_release

            post = read_monitor_post(row.raw_text or "", [row.buy_url] if row.buy_url else [])
            if of_an_older_release(shop_title, avg, max(buy, post and old_price(post, row.raw_text or "") or 0), comps, found):
                logger.info("Claude's valuation of %s left out: its sales may be of an earlier release", shop_title[:80])
                return None
        sources = [{"title": str(s.get("title") or s.get("url"))[:200], "url": _url(s.get("url"))}
                   for s in (v.get("sources") or [])[:8] if isinstance(s, dict) and _url(s.get("url"))]
        extracted = ExtractedLead(
            is_product_lead=True,
            title=title[:300],
            brand=str(v.get("brand") or "Unknown")[:120],
            sku=str(v.get("sku") or "N/A")[:120],
            buy_price_gbp=buy,
            retailer=str(v.get("retailer") or "Unknown Retailer")[:160],
            buy_url=buy_url,
            search_query=row.search_query,
            category=str(v.get("category") or "")[:40],
            image_url=row.image_url,
        )
        basis, basis_note = classify_single(comps, query=row.search_query, model="Claude")
        research = MarketResearchResult(
            avg_sold_price_gbp=round(avg, 2),
            comps=comps,
            value_driver=str(v.get("notes") or "")[:2000],
            sell_through_velocity=str(v.get("velocity") or "")[:500],
            risk_liquidity_notes=str(v.get("risks") or "")[:2000],
            sources=sources,
            model_used=model_used,
            price_basis=basis,
            price_basis_note=basis_note,
        )
        roi = calculate_uk_roi(
            buy_price_gbp=buy,
            avg_sold_price_gbp=research.avg_sold_price_gbp,
            fee_pct=runtime.platform_fee_pct,
            shipping_gbp=runtime.default_shipping_gbp,
            min_roi_pct=runtime.min_roi_pct,
            min_net_profit_gbp=runtime.min_net_profit_gbp,
            cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0,
        )
        payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime), cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0)
        from app.services.lego import enforce

        # Claude's set number counts only when the shop's post gives it (23 Dec: it filled in the wrong Daily Bugle)
        analysis = enforce(LeadAnalysis(extracted, research, roi, payout, SaturationResult()), runtime, row.raw_text or "", [row.buy_url or ""])
        if analysis is not None and analysis.research.price_basis == VERIFIED:
            # Claude read a stranger's post and says what it sold for. The links look like sales, but nobody here has opened them
            analysis.research.price_basis = AI_FOUND
            analysis.research.price_basis_note = (
                f"{analysis.research.price_basis_note} Claude found these sales; the app has not opened them. Open them before you buy.").strip()
        return analysis

    async def import_valuations(self, payload: dict) -> dict[str, int]:
        from app.services.worker import (  # local: worker imports research, keep this module light
            get_or_create_runtime_settings, snapshot_settings,
        )

        counts = {"deals": 0, "skipped": 0, "ignored": 0}
        with self.session_factory() as db:
            runtime = snapshot_settings(get_or_create_runtime_settings(db, self.settings))
        for v in (payload.get("valuations") or [])[:MAX_VALUATIONS]:
            if not isinstance(v, dict):
                continue
            try:
                lead_id = int(v.get("id"))
            except (TypeError, ValueError):
                counts["ignored"] += 1
                continue
            with self.session_factory() as db:
                row = db.get(BacklogLead, lead_id)
                late = row is not None and not row.deal_id and (row.status == "expired" or row.note == TIDIED)  # valued after all
                if row is None or (row.status != "pending" and not late):
                    counts["ignored"] += 1  # unknown, or already handled by an earlier poll
                    continue
                analysis = None if str(v.get("verdict") or "").lower() == "skip" else self._analysis(row, v, runtime)
                deal = self._resolve(db, row, analysis, v)
            if deal is None:
                counts["skipped"] += 1
                continue
            counts["deals"] += 1
            await self._notify(deal)
        logger.info("Claude valuations imported: %s", counts)
        return counts

    @staticmethod
    def _resolve(db: Session, row: BacklogLead, analysis: LeadAnalysis | None, v: dict) -> Deal | None:
        """Store the deal (or mark the lead skipped). Returns the detached deal, or None when skipped."""
        from app.services.worker import build_deal_from_analysis

        now = datetime.now(timezone.utc)
        if analysis is None:
            row.status, row.resolved_at = "skipped", now
            row.note = str(v.get("notes") or "not a priced product")[:500]
            db.commit()
            return None
        deal = build_deal_from_analysis(analysis, lead_meta={
            "guild_name": row.guild_name, "channel_name": row.channel_name,
            "channel_id": row.channel_id, "raw_text": row.raw_text,
            # leads stored before posted_at existed: when we received it; the LEGO hunt finds have no post
            "posted_at": _aware(row.posted_at or (row.created_at if row.guild_name != "Claude" else None)),
        })
        db.add(deal)
        db.flush()
        row.status, row.resolved_at, row.deal_id = "valued", now, deal.id
        db.commit()
        db.refresh(deal)
        _ = deal.comps
        db.expunge(deal)
        return deal

    async def _notify(self, deal: Deal) -> None:
        from app.services import worker

        try:
            if await worker.dispatch_user_notifications(deal, self.settings, self.session_factory, market=self.market_check,
                                                        already_told=self.watchlist.already_told if self.watchlist is not None else None):
                with self.session_factory() as db:
                    stored = db.get(Deal, deal.id)
                    if stored is not None:
                        stored.notified_at = datetime.now(timezone.utc)
                        db.commit()
        except Exception as exc:  # the deal is stored either way
            logger.warning("Backlog deal %s alert failed: %s", deal.id, exc)
        if self.auto_watch is not None:
            self.auto_watch.consider(deal.id)

    # ---- daily LEGO hunt -----------------------------------------------------------------------------------
    async def import_finds(self, payload: dict) -> dict[str, int]:
        """Claude's daily LEGO hunt: sealed sets on sale at UK retailers, each with eBay UK sold (new) comps."""
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        counts = {"deals": 0, "skipped": 0, "duplicates": 0, "ignored": 0}
        with self.session_factory() as db:
            runtime = snapshot_settings(get_or_create_runtime_settings(db, self.settings))
        cutoff = datetime.now(timezone.utc) - timedelta(days=HUNT_DEDUP_DAYS)
        for f in (payload.get("finds") or [])[:MAX_FINDS]:
            if not isinstance(f, dict):
                counts["ignored"] += 1
                continue
            buy, url = _num(f.get("buy_price_gbp")), _url(f.get("buy_url"))
            title = str(f.get("title") or "").strip()
            if not (buy and url and title):
                counts["ignored"] += 1
                continue
            set_no = str(f.get("set_number") or "").strip()[:20]
            digest = hashlib.sha256(f"legohunt:{url}|{buy:.2f}".encode()).hexdigest()[:64]
            with self.session_factory() as db:
                seen = db.execute(
                    select(BacklogLead.id).where(BacklogLead.dedup_hash == digest, BacklogLead.created_at >= cutoff)
                ).first()
                if seen:
                    counts["duplicates"] += 1  # same offer at the same price this week
                    continue
                row = BacklogLead(
                    dedup_hash=digest,
                    guild_name="Claude",
                    channel_name=HUNT_CHANNEL,
                    channel_id="",
                    raw_text=f"Title: {title}\n£{buy:.2f} at {f.get('retailer') or 'retailer'}. {f.get('notes') or ''}"[:4000],
                    buy_url=url,
                    image_url=_url(f.get("image_url")),
                    search_query=str(f.get("search_query") or (f"LEGO {set_no}" if set_no else title))[:200],
                    buy_price_gbp=round(buy, 2),
                    est_profit_gbp=None,
                    status="pending",
                )
                db.add(row)
                db.flush()
                v = {**f, "category": f.get("category") or "lego", "sku": f.get("sku") or set_no or "N/A",
                     "brand": f.get("brand") or "LEGO"}
                analysis = self._analysis(row, v, runtime, model_used="Claude (daily LEGO hunt)")
                deal = self._resolve(db, row, analysis, v)
            if deal is None:
                counts["skipped"] += 1
                continue
            counts["deals"] += 1
            await self._notify(deal)
        logger.info("LEGO hunt imported: %s", counts)
        return counts

    # ---- GitHub issue feeds --------------------------------------------------------------------------------
    async def _fetch_issue(self, issue_no: int | None = None, state: dict | None = None) -> tuple[int, dict | None, str]:
        issue_no = issue_no or self.settings.backlog_feed_issue
        state = state if state is not None else self.feed
        url = f"https://api.github.com/repos/{self.settings.radar_feed_repo}/issues/{issue_no}"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "issue-feed-reader/1.0"}
        if state["etag"]:
            headers["If-None-Match"] = state["etag"]
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code == 304:
            return 304, None, state["etag"]
        if resp.status_code != 200:
            return resp.status_code, None, ""
        return 200, resp.json(), resp.headers.get("ETag", "")

    async def _poll(self, state: dict, fetch, key: str, importer) -> dict[str, int] | None:
        state["checked_at"] = datetime.now(timezone.utc).isoformat()
        try:
            code, issue, etag = await fetch()
        except Exception as exc:
            state["error"] = str(exc)[:200]
            return None
        if code == 304:
            return None
        if code != 200 or not isinstance(issue, dict):
            state["error"] = f"GitHub HTTP {code}"
            return None
        state["etag"], state["error"] = etag, ""
        updated = str(issue.get("updated_at") or "")
        if updated and updated == state["updated_at"]:
            return None
        state["updated_at"] = updated
        payload = feed_payload(str(issue.get("body") or ""))
        if not payload or not payload.get(key):
            return None
        result = await importer(payload)
        state["imported_at"] = datetime.now(timezone.utc).isoformat()
        return result

    async def poll_feed(self) -> dict[str, int] | None:
        """Hourly valuations (issue backlog_feed_issue)."""
        return await self._poll(self.feed, self._fetch_issue, "valuations", self.import_valuations)

    async def poll_hunt(self) -> dict[str, int] | None:
        """Daily LEGO hunt finds (issue lego_hunt_feed_issue)."""
        issue_no = self.settings.lego_hunt_feed_issue
        if not issue_no:
            return None
        result = await self._poll(
            self.hunt_feed, lambda: self._fetch_issue(issue_no, self.hunt_feed), "finds", self.import_finds,
        )
        if result is not None:
            self.hunt_feed["last_result"] = result
        return result

    async def _loop(self) -> None:
        await asyncio.sleep(45)
        while True:
            for name, poll, enabled in (
                ("Valuation", self.poll_feed, self.settings.backlog_feed_issue),
                ("LEGO hunt", self.poll_hunt, self.settings.lego_hunt_feed_issue),
            ):
                if not enabled:
                    continue
                try:
                    await poll()
                except Exception as exc:
                    logger.warning("%s feed poll failed: %s", name, exc)
            await asyncio.sleep(max(60, int(self.settings.radar_feed_poll_seconds)))

    async def start(self) -> None:
        feeds = self.settings.backlog_feed_issue or self.settings.lego_hunt_feed_issue
        if self.settings.backlog_enabled and feeds and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="claude-backlog-feed")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        with self.session_factory() as db:
            rows = db.execute(
                select(BacklogLead.status).where(
                    (BacklogLead.status == "pending") | (BacklogLead.resolved_at >= since)
                )
            ).scalars().all()
        counts = {s: rows.count(s) for s in ("pending", "valued", "skipped", "expired")}
        feed = {k: v for k, v in self.feed.items() if k != "etag"}
        hunt = {k: v for k, v in self.hunt_feed.items() if k != "etag"}
        hunt["issue"] = self.settings.lego_hunt_feed_issue
        return {"enabled": self.settings.backlog_enabled, "ai_paused": bool(self.ai_paused()), "last_24h": counts,
                "junk_skipped": self.junk_skipped, "low_value_skipped": self.low_value_skipped, "feed": feed, "lego_hunt": hunt}

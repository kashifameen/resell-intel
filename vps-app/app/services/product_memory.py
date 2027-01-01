"""Remember products already checked, so the same product from another shop (or a restock) costs no AI call.

- A product that lost at this price or lower in the last 48 hours is skipped.
- A product that won in the last 7 days becomes a deal straight away at the new shop's price, reusing the stored
  sold value and sales: the restock of a winner is the best alert there is, and speed is what counts.
- The same winner from a dearer shop is added to the existing card as "also at".
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import islice
from threading import Lock
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Deal, Raffle, SoldComp
from app.schemas import SoldCompItem
from app.services.alert_speed import parse_posted
from app.services.edition_guard import by_name, priced_from_another, same_name, says_more, without_asides
from app.services.fast_price import MAX_MARKUP
from app.services.gems import is_gem
from app.services.lanes import is_worn
from app.services.lego import may_be_accessory
from app.services.link_checker import unwrap_affiliate
from app.services.monitor_embed import (branded_title, first_shop_url, names_brand, post_brand, read_monitor_post, retailer_name,
                                        without_brand)
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.postage import with_postage
from app.services.price_basis import ASK_ESTIMATE, VERIFIED
from app.services.product_key import plain_title
from app.services.research import calculate_uk_roi
from app.services.safe_web import host_of
from app.services.sales_speed import Known
from app.services.said_elsewhere import other_height, told_height, told_title
from app.services.same_item import (_FUNKO_SPECIAL_RE, _SHOP_TALK_RE, adds_something, is_same_item, kind_conflict, name_length, other_version, tidy_ends,
                                    title_tokens)
from app.services.stock_words import says_none_left, says_on_sale

WINNER_DAYS = 7  # a stored sold value is reused for this long
LOSER_HOURS = 48
ASK_HOURS = 24  # priced from other shops for want of sales: by tomorrow there may be some
VERIFIED_DAYS = 14  # priced from real eBay sales: win or lose, reused for longer (instant, and no lookup)
MOST_ALIKE = 8  # deals of one product looked at, newest first
KNOWN_LOSER, REPEAT_DRAW = "known_loser", "repeat_draw"  # NormalizedLead.not_priced: no profit by saved sales; this draw has its card already
REPEAT_HOURS = 6  # the same shop at the same price inside this window is the same post again
_TITLE_RE = re.compile(r"^[^\S\n]*Title:\s*(.+)$", re.IGNORECASE | re.MULTILINE)


def _numbers(tokens: frozenset[str]) -> frozenset[str]:
    return frozenset(w for w in tokens if any(c.isdigit() for c in w))


def same_product(a: frozenset[str], b: frozenset[str]) -> bool:
    """Strict on purpose: a wrong match would reuse the wrong sold price."""
    if len(a) < 3 or len(b) < 3:
        return False
    if _numbers(a) != _numbers(b):
        return False
    return len(a & b) / len(a | b) >= 0.8


# What a shop hangs on the end of a name: "| Argos", "*LIVE*", "- Clearance". Only shops that sell every maker's goods: "- Pokemon Center",
# "- Box", "| Xbox" and "- Harrods" say which product it is. Behind a dash, "Very" and "Boots" are names of products too
_SHOPS = r"argos|currys|john\s+lewis|smyths(?:\s+toys)?|amazon(?:\.co\.uk)?|tesco|asda|sainsbury'?s|littlewoods|the\s+entertainer|magic\s+madhouse|chaos\s+cards|zatu(?:\s+games)?|ebuyer|costco"
_ENDING_RE = re.compile(
    r"\s*(?:(?P<live>\*\s*(?:now\s+)?live\s*\*|\b(?:now|queue|is)\s+live|\|\s*(?:now\s+)?live)|[-–|(*]\s*(?:clearance|(?:on\s+)?sale|new\s+(?:release|in)|(?:price\s+)?drop|back|assortment)"
    rf"|\|\s*(?:{_SHOPS}|very|boots)(?:\s+uk)?|[-–]\s*(?:{_SHOPS})(?:\s+uk)?)[\s*)!.]*$", re.IGNORECASE)
_RECORD_RE = re.compile(r"\b(?:vinyl|\d*lps?|cds?|blu-?ray|dvd)\b", re.IGNORECASE)  # "Live" is the concert
_SHOPS_OWN_RE = re.compile(r"\badvent\s+calendar|\bhamper\b", re.IGNORECASE)  # each shop fills its own


def _name_alone(title: str) -> str:
    """The title without what the shop or the channel added to it, or whole when hardly anything would be left."""
    name = plain_title(title)
    if _SHOPS_OWN_RE.search(name):
        return name
    for _ in range(3):
        shorter = _SHOP_TALK_RE.sub(" ", name)
        ending = _ENDING_RE.search(shorter)
        if ending and not (ending["live"] and _RECORD_RE.search(name)):
            shorter = shorter[:ending.start()]
        shorter = tidy_ends(shorter)
        if shorter == name or name_length(shorter) < 3:
            break
        name = shorter
    return name


def _says_the_same(a: str, b: str) -> bool:
    """Eight words in ten alike is also true of an RX 9070 and an RX 9070 XT: what is left over must say nothing either way."""
    if a.lower().split() == b.lower().split():
        return True
    return all(is_same_item(ours, SoldCompItem(title=theirs, price_gbp=1)) for ours, theirs in ((a, b), (b, a)))


_POKEMON_CENTER_RE = re.compile(r"\bpok[eé]mon\s+cent(?:er|re)\b", re.IGNORECASE)


_DEARER_KINDS = frozenset({"hardback", "plush"})  # what a value says that names no binding or form can only be too low for these


def _another_on_the_radar(radar: str, title: str) -> bool:
    """All the radar's words are in "Combat Patrol: Chaos Space Marines" too, and the Pokémon Center's own box is worth twice the ordinary one.
    Nor is the ordinary one what the radar valued as a display, a chase, a "Collector's Edition", the Japanese or the hardback one."""
    if bool(_POKEMON_CENTER_RE.search(radar)) != bool(_POKEMON_CENTER_RE.search(title)):
        return True
    if adds_something(title, radar) or says_more(title, radar, may=_DEARER_KINDS):
        return True
    if "funko" in radar.lower() and set(_FUNKO_SPECIAL_RE.findall(radar.lower())) != set(_FUNKO_SPECIAL_RE.findall(title.lower())):
        return True
    return by_name(radar, title) and not same_name(_name_alone(radar), _name_alone(title))


@dataclass(frozen=True)
class Name:
    """What a product is called: its words, and its maker's when the post gave one."""
    title: str
    brand: str
    words: frozenset[str]
    own_words: frozenset[str]  # without the maker's

    @classmethod
    def of(cls, title: str, brand: str) -> "Name":
        title = without_asides(title)  # one shop's "(Game Card)" is no other game
        name = _name_alone(title)
        return cls(title, brand, title_tokens(name), title_tokens(without_brand(name, brand)) if brand else title_tokens(name))

    def is_same(self, other: "Name") -> bool:
        """The same product by the same maker. The maker's words are left out of the count, or two of its bracelets look alike."""
        if is_worn(self.title) or is_worn(other.title):
            return _says_the_same(self.title, other.title)  # one word more or less is another shoe
        both = bool(self.brand and other.brand)
        if not (same_product(self.own_words, other.own_words) if both else same_product(self.words, other.words)):
            return False
        if any(b and not names_brand(name, b) for b, name in ((self.brand, other.title), (other.brand, self.title))):
            return False
        ours, theirs = _name_alone(self.title), _name_alone(other.title)
        if other_version(self.title, other.title) or kind_conflict(*(_SHOP_TALK_RE.sub(" ", n.title) for n in (self, other))):
            return False  # asked with the endings on: one of them may be a version
        return not kind_conflict(ours, theirs) and may_be_accessory(ours) == may_be_accessory(theirs) and _says_the_same(ours, theirs)


def post_title(text: str) -> str:
    m = _TITLE_RE.search(text or "")
    return m.group(1).strip() if m else ""


_DRAW_WORD_RE = re.compile(r"raffle|ballot|\bdraws?\b|\bentries\b|\bwin\b|\bwinners?\b", re.IGNORECASE)


def _nothing_to_buy(signal: str, text: str) -> bool:
    """An invitation or a real draw, by the label of worker._draw and the post's own words. "Queue is live, enter now" has the label too."""
    return signal.startswith("🎟️") and ("By invitation" in signal or bool(_DRAW_WORD_RE.search(text)))


def _is_draw(deal: Deal) -> bool:
    return _nothing_to_buy(deal.price_signal or "", deal.raw_text or "")


def _host(url: str) -> str:
    return host_of(url).removeprefix("www.")


def _shop_of(url: str | None) -> str:
    """The shop, also behind an affiliate link."""
    return _host(unwrap_affiliate(url or ""))


def _aware(dt: datetime | None) -> datetime:
    dt = dt or datetime.now(timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class MemoryResult:
    action: str  # "skip" | "deal" | "also_at"
    deal: Deal | None = None
    why: str = ""
    known: Known | None = None  # what it sells for, when that is too little for the user's bar


class ProductMemory:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self.stats: Counter = Counter()
        self._known: dict[tuple[str, str], tuple] = {}  # (deal id, title) -> its names and their words
        self._names_lock = Lock()  # a shop's whole list is looked up in a thread, posts on the event loop

    def _candidates(self, db: Session) -> list:
        """The recent valued deals, newest first: only the few columns the match needs. This runs for every post, and
        loading 600 whole deals with their sales each time froze the app for minutes (23 Dec)."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=VERIFIED_DAYS)
        return list(db.execute(
            select(Deal.id, Deal.title, Deal.ingested_at, Deal.price_basis, Deal.qualified, Deal.bundle_items_json)
            .where(Deal.ingested_at >= cutoff, Deal.owner_user_id.is_(None), Deal.status != "passed",
                   Deal.avg_sold_price_gbp > 0, Deal.buy_price_gbp > 0)
            .order_by(Deal.ingested_at.desc()).limit(600)
        ).all())

    def _names(self, db: Session, rows: list) -> dict[tuple[str, str], tuple]:
        """Each deal's own title and the title of the post it came from, with their words; worked out once per deal."""
        wanted = {(r.id, r.title) for r in rows}
        with self._names_lock:
            new = [key for key in wanted if key not in self._known]
            if len(self._known) > 3000:
                self._known = {k: v for k, v in self._known.items() if k in wanted}
            for start in range(0, len(new), 200):
                part = dict(new[start:start + 200])
                for deal_id, raw in db.execute(select(Deal.id, Deal.raw_text).where(Deal.id.in_(part))):
                    brand = post_brand(raw or "")
                    names = (part[deal_id], branded_title(told_title(raw or ""), brand))
                    if brand and not names_brand(part[deal_id], brand):
                        names = ()  # priced from sales of any maker's (before 23 Dec): its value is not one to use again
                    self._known[(deal_id, part[deal_id])] = tuple(Name.of(name, brand) for name in names)
            return self._known

    def _recent(self, db: Session) -> list[tuple[str, tuple]]:
        """(deal id, its names) of every deal still good to answer from, newest first."""
        now = datetime.now(timezone.utc)
        rows = self._candidates(db)
        names = self._names(db, rows)
        out = []
        for row in rows:
            if (row.bundle_items_json or "[]") not in ("[]", "null"):
                continue
            limit = timedelta(hours=ASK_HOURS) if row.price_basis == ASK_ESTIMATE else timedelta(days=VERIFIED_DAYS) if row.price_basis == "verified" else \
                timedelta(days=WINNER_DAYS) if row.qualified else timedelta(hours=LOSER_HOURS)
            if now - _aware(row.ingested_at) <= limit:
                out.append((row.id, names.get((row.id, row.title), ())))
        return out

    @staticmethod
    def _finds(text: str, recent: list[tuple[str, tuple]] | dict[frozenset[str], list]) -> Iterator[str]:
        """The ids of the recent deals for this post's product, newest first. ``recent`` may come from ``_by_numbers``."""
        wanted = Name.of(told_title(text), post_brand(text))
        if len(wanted.words) < 3:
            return
        if isinstance(recent, dict):
            recent = recent.get(_numbers(wanted.words), [])
        yield from (deal_id for deal_id, names in recent if any(wanted.is_same(known) for known in names))

    def _find(self, text: str, recent: list[tuple[str, tuple]] | dict[frozenset[str], list]) -> str:
        return next(self._finds(text, recent), "")

    @staticmethod
    def _by_numbers(recent: list[tuple[str, tuple]]) -> dict[frozenset[str], list]:
        """The recent deals by the numbers in their names, which must be the same for a match, so that a long list of titles
        is not compared with every one of them."""
        out: dict[frozenset[str], list] = defaultdict(list)
        for deal_id, names in recent:
            for name in names:
                out[_numbers(name.words)].append((deal_id, (name,)))
        return out

    def _match(self, db: Session, text: str) -> Deal | None:
        if len(title_tokens(post_title(text))) < 3:
            return None
        found = self._find(text, self._recent(db))
        return db.get(Deal, found) if found else None  # only the match is loaded in full

    @staticmethod
    def _of_another(text: str, known: Deal) -> bool:
        """Is the stored price one of another edition (from before the edition guard, or the sales of a gift set), or of the same thing told otherwise?"""
        told, theirs = told_title(text), told_title(known.raw_text) or known.title
        height = told_height(post_title(text), text)
        return priced_from_another(told, [c.title for c in known.comps]) or says_more(told, theirs) or height != told_height(post_title(known.raw_text), known.raw_text) \
            or any(other_height(height, c.title) for c in known.comps)

    def _match_told_alike(self, db: Session, text: str, draw: bool = False) -> Deal | None:
        """The newest deal whose price is good for this post. Two shops write one book with and without "Hardback": each finds its own again,
        or every one of their posts would be a paid search. Plain stock told in the last hours goes before a draw told since then: this post
        repeats the former."""
        if len(title_tokens(post_title(text))) < 3:
            return None
        other, newest = False, None
        for found in islice(self._finds(text, self._recent(db)), MOST_ALIKE):
            known = db.get(Deal, found)
            if known is not None and not self._of_another(text, known):
                if newest is None and (draw or not _is_draw(known)):
                    return known
                if not _is_draw(known) and datetime.now(timezone.utc) - _aware(known.ingested_at) < timedelta(hours=REPEAT_HOURS):
                    return known
                newest = newest or known
            other = True
        if newest is not None:
            return newest
        if other:
            self.stats["priced_from_another_edition"] += 1  # it is priced anew
        return None

    def _last_at(self, db: Session, text: str, shop: str, *, told_as_draw: bool = False) -> Deal | None:
        """This shop's own last card of the product, or its last one that was told as a draw."""
        for found in islice(self._finds(text, self._recent(db)), MOST_ALIKE):
            deal = db.get(Deal, found)
            if deal is not None and _shop_of(deal.buy_url) == _shop_of(shop) and not self._of_another(text, deal) \
                    and (not told_as_draw or deal.notified_at is not None and (deal.price_signal or "").startswith("🎟️")):
                return deal
        return None

    @staticmethod
    def _radar_rows(db: Session) -> list[Raffle]:
        return list(db.execute(
            select(Raffle).where(Raffle.status == "open", Raffle.source == "radar", Raffle.recommendation != "skip",
                                 Raffle.retail_price_gbp > 0, Raffle.est_resale_low_gbp > 0)
            .order_by(Raffle.created_at.desc()).limit(200)
        ).scalars())

    def _radar_names(self, db: Session) -> list[tuple[Raffle, frozenset[str]]]:
        return [(raffle, title_tokens(raffle.title)) for raffle in self._radar_rows(db)]

    def _radar_match(self, db: Session, text: str, rows: list[tuple[Raffle, frozenset[str]]] | None = None) -> Raffle | None:
        """A product on the release radar (hyped, valued by Claude/AI) that a shop now has in stock."""
        told = told_title(text)
        tokens = title_tokens(told)
        if len(tokens) < 3:
            return None
        for raffle, wanted in self._radar_names(db) if rows is None else rows:
            if len(wanted) >= 3 and (wanted <= tokens or same_product(tokens, wanted)) \
                    and not adds_something(raffle.title, told) and not _another_on_the_radar(raffle.title, told):
                return raffle
        return None

    def knows(self, text: str) -> bool:
        """A product checked recently or on the release radar: handled from memory (no AI), whatever the channel
        or budget."""
        with self.session_factory() as db:
            return self._match(db, text) is not None or self._radar_match(db, text) is not None

    def knows_which(self, texts: list[str], radar: bool = True) -> list[bool]:
        """``knows`` for a shop's whole list with one read of the database. Slow for a long list: call it in a thread.

        ``radar=False`` leaves the release radar out, for a question about the radar's own products."""
        if not texts:
            return []
        with self.session_factory() as db:
            recent, rows = self._by_numbers(self._recent(db)), self._radar_names(db) if radar else []
            return [bool(self._find(t, recent)) or (bool(rows) and self._radar_match(db, t, rows) is not None) for t in texts]

    def _from_radar(self, db: Session, raffle: Raffle, lead, runtime, price: float, shop: str, text: str,
                    shop_name: str = ""):
        if price > float(raffle.retail_price_gbp) * 1.10:
            self.stats["radar_over_retail"] += 1
            return MemoryResult("skip", why="on the release radar, but priced above retail")
        if float(raffle.est_resale_low_gbp) > price * MAX_MARKUP:
            self.stats["radar_too_good"] += 1
            return None  # a guess from before the release does not prove four times the price: sales have to
        runtime = with_postage(runtime, raffle.title, price)
        roi = calculate_uk_roi(
            buy_price_gbp=price, avg_sold_price_gbp=float(raffle.est_resale_low_gbp),
            fee_pct=runtime.platform_fee_pct, shipping_gbp=runtime.default_shipping_gbp,
            min_roi_pct=runtime.min_roi_pct, min_net_profit_gbp=runtime.min_net_profit_gbp,
            cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0,
        )
        if not roi.qualified:
            self.stats["radar_no_margin"] += 1
            return None  # the estimate was a guess made before release: let real eBay sales decide
        from app.services.normalizer import classify_deal_category

        payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime),
                                       cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0)
        best = payout.best
        title = told_title(text) or post_title(text) or raffle.title  # with the "Hobby Box" the shop left out: the next post of it is judged by that name
        category, platform = classify_deal_category(lead.channel_name, title=title, buy_url=shop or "")
        deal = Deal(
            guild_name=lead.guild_name, channel_name=lead.channel_name, channel_id=lead.channel_id, raw_text=text,
            posted_at=parse_posted(getattr(lead, "timestamp", "")),
            category=category, source_platform=platform, title=title[:300],
            retailer=shop_name or raffle.retailer or "Unknown Retailer", buy_url=shop or "",
            buy_price_gbp=roi.buy_price_gbp, stock_urgency="Check Stock" if getattr(lead, "kind", "") == "draw" else "Hot list", avg_sold_price_gbp=roi.avg_sold_price_gbp,
            price_signal=(getattr(lead, "price_signal", "") or "")[:160],
            fee_pct_used=roi.fee_pct, fee_amount_gbp=roi.fee_amount_gbp, shipping_gbp=roi.shipping_gbp,
            net_profit_gbp=roi.net_profit_gbp, net_roi_pct=roi.net_roi_pct, qualified=True,
            cashback_gbp=roi.cashback_gbp,
            value_driver=(raffle.verdict_note or "").split("\n")[0][:500],
            risk_liquidity_notes="Estimate only: this is a new release with few or no sold prices yet.",
            image_url=raffle.image_url or "", sources_json=raffle.sources_json or "[]",
            payout_matrix_json=json.dumps(payout.rows_as_dicts()),
            best_exit_platform=best.platform if best else "",
            best_exit_net_gbp=best.net_profit_gbp if best else None,
            best_exit_roi_pct=best.roi_pct if best else None,
            price_basis="ai_estimate",
            price_basis_note=(f"On the release radar: resale estimated at £{raffle.est_resale_low_gbp:.0f}–"
                              f"£{raffle.est_resale_high_gbp or raffle.est_resale_low_gbp:.0f} "
                              f"({raffle.hype or 'unknown'} hype), priced here at the low end. No sold prices yet: "
                              "check before buying."),
            value_low_gbp=float(raffle.est_resale_low_gbp), value_market_gbp=float(raffle.est_resale_low_gbp),
            value_high_gbp=float(raffle.est_resale_high_gbp or raffle.est_resale_low_gbp),
            price_confidence="low", confidence_score=20, confidence_note="a release-radar estimate from before any sales",
        )
        db.add(deal)
        db.commit()
        db.refresh(deal)
        _ = deal.comps
        self.stats["radar_in_stock"] += 1
        return MemoryResult("deal", deal=deal, why="a release-radar product is in stock at retail")

    def is_recent_winner(self, text: str) -> bool:
        with self.session_factory() as db:
            deal = self._match(db, text)
            return bool(deal is not None and deal.qualified)

    def handle(self, lead, runtime) -> MemoryResult | None:
        """None = unknown product, analyse as usual."""
        from app.services.free_screen import parse_price

        from app.services.monitor_embed import first_ebay_item_url

        text, urls = lead.unified_text or "", list(lead.urls or [])
        post = read_monitor_post(text, urls)
        price = (post.price if post and post.price else None) or parse_price(text)
        shop = (post.product_url if post else "") or first_shop_url(text, urls)
        if not shop and "ebay" in (lead.channel_name or "").lower():
            shop = first_ebay_item_url(text, urls)
        shop_name = (post.retailer if post and post.retailer else "") or (retailer_name(shop) if shop else "")
        if not price:
            return None
        with self.session_factory() as db:
            draw = getattr(lead, "kind", "") == "draw"
            to_enter = draw and _nothing_to_buy(getattr(lead, "price_signal", "") or "", text)
            known = self._match_told_alike(db, text, to_enter)
            if known is None:
                raffle = self._radar_match(db, text)
                return self._from_radar(db, raffle, lead, runtime, price, shop, text, shop_name) if raffle is not None else None
            source = (lead.guild_name or "").strip()
            if source and source != (known.guild_name or "").strip():
                seen = [s for s in (known.seen_in or "").split(", ") if s]
                if source not in seen and len(seen) < 6:  # e.g. Discord and HotUKDeals both posted it: more trust
                    known.seen_in = ", ".join([*seen, source])[:300]
                    db.commit()
                    self.stats["second_source"] += 1
            runtime = with_postage(runtime, known.title, price, known.category)
            roi = calculate_uk_roi(
                buy_price_gbp=price, avg_sold_price_gbp=known.avg_sold_price_gbp,
                fee_pct=runtime.platform_fee_pct, shipping_gbp=runtime.default_shipping_gbp,
                min_roi_pct=runtime.min_roi_pct, min_net_profit_gbp=runtime.min_net_profit_gbp,
            cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0,
            )
            age = datetime.now(timezone.utc) - _aware(known.ingested_at)
            if not roi.qualified:
                self.stats["known_loser"] += 1
                # (a draw is no loser for making too few percent: where its profit rests on no real sales, it stays unknown)
                lead.not_priced = KNOWN_LOSER if not draw or known.price_basis == VERIFIED or roi.net_profit_gbp < max(0.01, runtime.min_net_profit_gbp or 0) else ""
                if draw and known.price_basis == VERIFIED and (age < timedelta(hours=LOSER_HOURS) or roi.net_profit_gbp >= max(0.01, runtime.min_net_profit_gbp or 0)):
                    # entering ties up no money, so the £ bar alone decides (raffles.tell_priced), and real sales of these days go before an AI's guess.
                    # No card of it in this memory: it would hide older stock
                    lead.saved_sales = SimpleNamespace(
                        title=known.title, retailer=shop_name or known.retailer, buy_url=shop or "", buy_price_gbp=roi.buy_price_gbp, avg_sold_price_gbp=roi.avg_sold_price_gbp,
                        net_profit_gbp=roi.net_profit_gbp, qualified=False, notified_at=None, price_basis=known.price_basis, price_basis_note=known.price_basis_note,
                        comps=[SimpleNamespace(price_gbp=c.price_gbp, url=c.url) for c in known.comps])
                return MemoryResult("skip", why="checked recently: no profit at this price", known=Known.of(known))
            same_shop = bool(shop) and _host(shop) == _host(known.buy_url)
            known_dead = (known.link_status or "") in ("sold", "expired")  # its link died: this post is a restock
            # A draw is nothing to simply buy, so plain stock is news after it, and a draw is after stock. At the draw's own shop only when the post
            # says that it is in stock: else it is another monitor's word of the same draw
            here, said = bool(shop) and _shop_of(shop) == _shop_of(known.buy_url), says_on_sale(text)
            if draw:  # one of an invitation is asked elsewhere, by its page (raffles.invitation_told)
                own = self._last_at(db, text, shop, told_as_draw=True) if shop and "By invitation" not in (lead.price_signal or "") else None
            else:
                own = known if here else self._last_at(db, text, shop) if shop else None
            after_a_draw = own is not None and (draw or _is_draw(own))
            on_sale_now = not draw and (said if after_a_draw else _is_draw(known) and not says_none_left(text))
            # (stock that this shop's own last card told, too, when a draw elsewhere came in between)
            if own is not None and (not on_sale_now if after_a_draw else own.qualified) and price >= own.buy_price_gbp - 0.01 and (own.link_status or "") not in ("sold", "expired") \
                    and datetime.now(timezone.utc) - _aware(own.ingested_at) < timedelta(hours=REPEAT_HOURS):
                self.stats["repeat_post"] += 1
                if draw:
                    lead.not_priced = REPEAT_DRAW
                return MemoryResult("skip", why="another post of what this shop's last card says")
            if known.qualified and not known_dead and not on_sale_now and not to_enter and price >= known.buy_price_gbp - 0.01:
                if same_shop and age < timedelta(hours=REPEAT_HOURS):
                    self.stats["repeat_post"] += 1
                    return MemoryResult("skip", why="same shop and price as a card already on the feed")
                if not same_shop and shop and age < timedelta(hours=LOSER_HOURS):
                    also = json.loads(known.also_at_json or "[]")
                    if not any(_host(a.get("url", "")) == _host(shop) for a in also):
                        also.append({"retailer": shop_name, "url": shop, "price_gbp": round(price, 2)})
                        known.also_at_json = json.dumps(also[:6])
                        db.commit()
                    self.stats["also_at"] += 1
                    return MemoryResult("also_at", why="dearer shop for a card already on the feed")
            payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime),
                                           cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0)
            best = payout.best
            skip = {"id", "ingested_at", "posted_at", "status", "notified_at", "also_at_json", "actual_buy_gbp", "actual_sell_gbp",
                    "realized_profit_gbp", "link_status", "link_status_detail", "link_checked_at", "link_dead_since",
                    "link_dead_strikes", "link_unknown_streak", "before_move_json", "page_answer_json", "cart_url"}
            fields = {c.key: getattr(known, c.key) for c in Deal.__table__.columns if c.key not in skip}
            checked = _aware(known.ingested_at).strftime("%-d %b")
            fields.update(
                guild_name=lead.guild_name, channel_name=lead.channel_name, channel_id=lead.channel_id, raw_text=text,
                posted_at=parse_posted(getattr(lead, "timestamp", "")),
                buy_price_gbp=roi.buy_price_gbp, buy_url=shop or "", retailer=shop_name or known.retailer,
                price_signal=(getattr(lead, "price_signal", "") or "")[:160],  # this post's own, not the earlier one's
                # a draw or an invitation is not "back in stock"
                stock_urgency="Check Stock" if draw else "Restock" if (same_shop or known_dead) else known.stock_urgency,
                fee_pct_used=roi.fee_pct, fee_amount_gbp=roi.fee_amount_gbp, shipping_gbp=roi.shipping_gbp,
                net_profit_gbp=roi.net_profit_gbp, net_roi_pct=roi.net_roi_pct, qualified=roi.qualified,
                cashback_gbp=roi.cashback_gbp,
                disqualification_reason=roi.disqualification_reason,
                payout_matrix_json=json.dumps(payout.rows_as_dicts()),
                best_exit_platform=best.platform if best else "",
                best_exit_net_gbp=best.net_profit_gbp if best else None,
                best_exit_roi_pct=best.roi_pct if best else None,
                model_used=f"Saved price from {checked} (no new lookup)",
                price_basis_note=(f"{known.price_basis_note or ''} Sold price reused from the same product checked on "
                                  f"{checked} (no new lookup).").strip(),
            )
            deal = Deal(**fields)
            comp_skip = {"id", "deal_id"}
            for comp in known.comps:
                deal.comps.append(SoldComp(**{c.key: getattr(comp, c.key) for c in SoldComp.__table__.columns
                                              if c.key not in comp_skip}))
            deal.is_gem = is_gem(deal)
            db.add(deal)
            db.commit()
            db.refresh(deal)
            _ = deal.comps
            self.stats["hot_restock" if known.qualified else "cheaper_now_wins"] += 1
            return MemoryResult("deal", deal=deal, why="reused the sold price of a product checked recently")

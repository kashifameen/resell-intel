"""Decide which Discord channels are worth paying AI for: flips, releases and deals, never chat.

Every forwarded post costs money to analyse, and the server has hundreds of channels. A channel is watched when
its name or category says it carries resellable deals (flips, releases, restocks, price errors, TCG, LEGO,
sneakers, clothing brands, UK retailers...), or when it has already produced qualifying deals. Anything about
tickets, chat, rules/info, giveaways or non-UK regions is skipped. (Shoes were too until 28 Dec 2026: which of them
are worth a price check is decided post by post, in services/streetwear.py.) The admin can force any channel either way.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Deal, DiscordChannel
from app.services.price_basis import ASK_ESTIMATE
from app.services.shop_list import SECOND_GUILD, shop_bucket

TOKEN_RE = re.compile(r"[a-z0-9]+")

# Whole tokens (after splitting on anything that isn't a letter/digit). A match in the channel OR its category skips it.
SKIP_TOKENS = {
    "tracker",  # eBay sale trackers: price data, nothing to buy
    # tickets / events
    "ticket", "tickets", "ticketing", "concert", "concerts", "gig", "gigs", "festival", "festivals", "event", "events",
    "presale", "presales",
    # talk, admin, meta
    "chat", "chats", "general", "offtopic", "lounge", "talk", "discussion", "discussions", "questions", "question",
    "help", "support", "success", "successes", "wins", "checkouts", "feedback", "suggestions", "suggestion", "rules",
    "announcement", "announcements", "news", "updates", "welcome", "info", "information", "faq", "faqs", "guide",
    "guides", "read", "readme", "tutorial", "tutorials", "verify", "verification", "roles", "role", "staff", "mod", "mods",
    "moderator", "admin", "logs", "log", "bot", "bots", "commands", "cmds", "memes", "meme", "media", "pics",
    "introductions", "intros", "giveaway", "giveaways", "polls", "vouches", "vouch", "partners", "partnership",
    "sponsors", "affiliates", "tickets", "ticket", "music", "voice", "vc", "afk", "staffchat", "invites", "boosters",
    "leaderboard", "levels", "booking", "bookings", "calendar", "schedule", "results", "testimonials", "reviews",
    # not this business
    "crypto", "nft", "nfts", "stocks", "forex", "trading212", "betting", "bets", "bet", "casino", "gambling",
    "matched", "food", "takeaway", "travel", "flights", "holidays", "cashback", "surveys", "bank", "banking",
    "referrals", "referral",
    # second-hand (brand-new stock only)
    "vinted", "depop", "preloved", "secondhand", "used", "thrift", "thrifted", "vintage", "unsealed", "singles",
    "graded", "slabs", "slab", "psa", "cgc", "bgs", "gumtree", "marketplace", "preowned", "refurbished", "refurb",
    # not UK
    "us", "usa", "canada", "ca", "eu", "europe", "de", "fr", "nl", "es", "it", "au", "australia", "nz", "jp",
}

# Signals that a channel carries resellable deals (any match in name or category).
WATCH_TOKENS = {
    # flips / deals / releases
    "flip", "flips", "flipping", "flipped", "resell", "reselling", "arbitrage", "arb", "deal", "deals", "release",
    "releases", "restock", "restocks", "drop", "drops", "price", "error", "errors", "priceerror", "priceerrors",
    "glitch", "glitches", "clearance", "discount", "discounts", "sale", "sales", "offer", "offers", "off",
    "percent", "bargain", "bargains", "cheap", "steals", "steal", "profit", "profitable", "monitor",
    "monitors", "scraper", "scrapers", "alert", "alerts", "raffle", "raffles", "ballot", "ballots", "draws", "instore", "finds", "freebies", "lowest",
    # collectables
    "tcg", "pokemon", "pokémon", "cards", "card", "sealed", "bulk", "booster", "boosters", "etb", "etbs",
    "onepiece", "yugioh", "mtg", "magic", "lorcana", "topps", "panini", "lego",
    "preorder", "preorders", "inviteonly", "collectors", "steelbook", "steelbooks",
    "minifig", "minifigs", "minifigures", "funko", "toys", "toy", "collectibles", "collectables", "hotwheels",
    "squishmallows", "jellycat", "warhammer", "figures",
    # the resell lanes (services/lanes.py): "pop-mart" and "games-workshop" are read as one word too
    "popmart", "labubu", "skullpanda", "blindbox", "blindboxes", "gamesworkshop", "blacklibrary", "horusheresy", "40k",
    "vinyl", "vinyls", "records", "rsd", "books", "waterstones", "foliosociety", "goldsboro", "illumicrate", "fairyloot", "brokenbinding",
    "fragrance", "fragrances", "perfume", "perfumes", "aftershave", "giftset", "giftsets", "sharkninja", "shark", "oralb", "ghd",
    # shoes
    "shoe", "shoes", "sneaker", "sneakers", "trainer", "trainers", "footwear", "kicks", "nike", "jordan", "jordans",
    "dunk", "dunks", "yeezy", "yeezys", "adidas", "asics", "newbalance", "snkrs", "footlocker", "footasylum", "jd", "prodirect", "offspring", "schuh",
    "crocs", "salomon", "hoka", "ugg", "uggs", "saucony", "kith", "bstn", "dsml", "crtz",
    # clothing
    "ralph", "lauren", "polo", "outerwear", "jackets", "coats", "designer", "clothing", "clothes",
    "streetwear", "stussy", "carhartt", "patagonia", "northface", "tnf", "arcteryx", "barbour", "stoneisland",
    "moncler", "supreme", "palace", "corteiz", "trapstar", "online",
    # marketplaces / UK retail
    "ebay", "amazon", "argos", "currys", "smyths", "tesco", "asda", "sainsburys",
    "johnlewis", "selfridges", "costco", "aldi", "lidl", "bm", "homebargains", "tkmaxx", "zavvi", "hmv",
    "ebuyer", "boxcouk", "retail",
    # tech
    "tech", "electronics", "iphone", "iphones", "apple", "ipad", "macbook", "samsung", "pixel", "console",
    "consoles", "ps5", "playstation", "xbox", "nintendo", "switch", "gpu", "gpus", "dyson", "ninja", "airpods",
}

CHAT_TOKENS = {"chat", "chats", "general", "offtopic", "lounge", "talk", "discussion", "discussions"}
SCRAPER_TOKENS = {"scraper", "scrapers", "monitor", "monitors"}
RECORD_TOKENS = {"vinyl", "vinyls", "records", "rsd"}
# A lane's word that is as often about something else ("world-records", "shark-tank", "accounting-books"): it opens a channel only beside a
# word of selling, another word above, or one of these
UNSURE_TOKENS = {"vinyl", "vinyls", "records", "books", "shark", "40k"}
SURE_BESIDE = {"uk", "signed", "limited", "exclusive", "exclusives", "special", "edition", "editions", "stock", "oos", "new", "shop", "shops", "store", "stores", "vacuum", "vacuums"}
# A scraper's channel that is about the scraper, and monitors that are no scraper
ABOUT_IT_TOKENS = {"request", "requests", "status", "setup", "support", "settings", "config", "dev", "test", "testing"}
SCREEN_TOKENS = {"baby", "gaming", "pc", "desk", "computer", "ultrawide", "heart", "rate", "blood", "pressure"}

HISTORY_DAYS = 30  # how far back a channel's results count (brand-new deals only)
PRUNE_AFTER = 20  # analysed new-item deals before a channel can be judged on its win rate
PRUNE_WIN_RATE = 0.02  # below 2% winners after PRUNE_AFTER deals => skipped (free eBay check only)
PROVEN_WINNERS = 2  # proven = at least this many winners...
PROVEN_WIN_RATE = 0.05  # ...and at least a 5% win rate: always watched, first in line for the AI budget
# Raffles/releases don't become "deals", so these channels are never pruned on their win rate
NEVER_PRUNE_TOKENS = {"raffle", "raffles", "ballot", "ballots", "draw", "draws", "release", "releases",
                      "drops", "drop", "preorder", "preorders", "invites", "inviteonly", "invitation", "invitations",
                      "flip", "flips"}


# Channels the user picked as priority: always watched and first for the AI budget, like the online-flips hub.
# Matched on the channel name with emoji and separators removed (e.g. "⚡┇restock-oos-monitor" -> "restock-oos-monitor").
PRIORITY_CHANNELS: set[str] = set()


def plain_channel_name(name: str) -> str:
    return "-".join(TOKEN_RE.findall((name or "").lower()))


def set_priority_channels(names: str) -> None:
    PRIORITY_CHANNELS.clear()
    PRIORITY_CHANNELS.update(plain_channel_name(n) for n in (names or "").split(",") if plain_channel_name(n))


def is_priority_channel(name: str) -> bool:
    return plain_channel_name(name) in PRIORITY_CHANNELS


def is_focus_channel(name: str, category: str = "") -> bool:
    """The user's online-flips channel or a priority channel they picked: always watched and treated as proven."""
    if is_priority_channel(name):
        return True
    tokens = channel_tokens(name, category)
    return "online" in tokens and bool(tokens & {"flip", "flips", "flipping"})
REFRESH_SECONDS = 3600


def channel_tokens(*parts: str) -> set[str]:
    tokens: set[str] = set()
    for part in parts:
        low = (part or "").lower()
        words = TOKEN_RE.findall(low)
        tokens.update(words)
        # joined pairs so "price-error", "new-balance", "north-face", "john-lewis", "one-piece" match too
        tokens.update(a + b for a, b in zip(words, words[1:]))
    return tokens


def skip_words(name: str, category: str = "") -> list[str]:
    """The words that rule a channel out, whatever it has produced."""
    name_tokens, cat_tokens = channel_tokens(name), channel_tokens(category)
    if name_tokens & SCRAPER_TOKENS and not name_tokens & (ABOUT_IT_TOKENS | SCREEN_TOKENS):
        cat_tokens -= CHAT_TOKENS  # a shop scraper that stands among the chat channels posts goods, not talk
    skip = (name_tokens | cat_tokens) & SKIP_TOKENS
    words = set(TOKEN_RE.findall((name or "").lower()))
    if words & SCRAPER_TOKENS and words & ABOUT_IT_TOKENS and words <= SCRAPER_TOKENS | ABOUT_IT_TOKENS:
        skip |= words & ABOUT_IT_TOKENS  # "monitor-requests". Not "stock-status-monitor"
    if "uk" in name_tokens:
        skip -= {"eu", "europe"}  # "filtered-shopify-uk-eu": the price in the post says which of the two it is
    if "early" in name_tokens:
        skip -= {"info", "information"}  # "early-info" names what comes out next
    if name_tokens & RECORD_TOKENS:
        skip.discard("music")  # "music-vinyl" sells records, "music" is where people talk about it
    if name_tokens & {"flip", "flips"} and name_tokens & {"news", "updates", "releases"}:
        skip -= {"news", "updates"}  # #flip-news-releases and #flip-updates carry staff drop sheets
    from app.services.local_marketplace import is_fb_marketplace_channel

    if is_fb_marketplace_channel(name, category):
        skip.discard("marketplace")  # Birmingham-only Facebook Marketplace filter runs in normalizer.py
    return sorted(skip)


_HIDDEN_RE = re.compile(r"\s*_+hidden_+\s*", re.IGNORECASE)


def is_hidden(name: str) -> bool:
    """Discord's stand-in for the name of a channel the account may not open: nothing is ever posted from it."""
    return bool(_HIDDEN_RE.fullmatch(name or ""))


def score_channel(name: str, category: str = "", *, produced_deals: bool = False) -> tuple[bool, str]:
    """(watch?, short reason) from the channel's name and category alone."""
    name_tokens = channel_tokens(name)
    cat_tokens = channel_tokens(category)
    skip = skip_words(name, category)
    if skip == ["invites"] and "invites" in name_tokens and name_tokens & WATCH_TOKENS:
        skip = []  # "amazon-invites" is about buying by invitation, "server-invites" about joining the server
    if skip:
        return False, f"skip: {', '.join(skip[:3])}"
    from app.services.local_marketplace import is_fb_marketplace_channel

    if is_fb_marketplace_channel(name, category):
        return True, "deals: facebook marketplace (Birmingham only)"
    found = (name_tokens | cat_tokens) & WATCH_TOKENS
    hits = sorted(found)
    if hits and (found - UNSURE_TOKENS or len(found & RECORD_TOKENS) > 1 or name_tokens & SURE_BESIDE
                 or (found & RECORD_TOKENS and "music" in name_tokens | cat_tokens)):
        return True, f"deals: {', '.join(hits[:3])}"
    if produced_deals:
        return True, "has produced qualifying deals"
    return False, "no deal signal in name"


class ChannelPicker:
    """Watch decisions for every channel, with admin overrides and per-channel deal history."""

    def __init__(
        self, session_factory: sessionmaker[Session], enabled: bool = True, min_profit=lambda: 30.0
    ) -> None:
        self.session_factory = session_factory
        self.enabled = enabled
        self.min_profit = min_profit  # the feed's profit bar (admin setting): what counts as a winner
        self._overrides: dict[str, str] = {}
        self._stats: dict[str, tuple[int, int]] = {}  # channel name -> (analysed, winners) in the window, new items
        self._shop_stats: dict[str, tuple[int, int]] = {}  # one of our shop watchers -> the same, by different products
        self._winner_profit: dict[str, float] = {}  # channel name -> median net profit of its winners
        self._fast_winners: dict[str, int] = {}  # channel name -> winners with 3+ eBay UK sales in 30 days
        self._high_value_winners: dict[str, int] = {}  # channel name -> £30+ net profit winners with 3+ eBay UK sales/30d
        self._second_hand: dict[str, int] = {}  # channel name -> second-hand deals it produced (not counted above)
        self._cache: dict[str, tuple[bool, str]] = {}
        self._refreshed = 0.0
        self.refresh()

    def refresh(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)
        self._refreshed = time.monotonic()
        try:
            floor = float(self.min_profit())
            with self.session_factory() as db:
                self._overrides = {
                    row.id: row.override
                    for row in db.execute(select(DiscordChannel).where(DiscordChannel.override != "")).scalars()
                }
                winner = (Deal.qualified.is_(True)) & (Deal.net_profit_gbp >= floor)
                # what other shops ask proves nothing: only a price from sales makes a channel or shop proven
                paid_for = Deal.price_basis != ASK_ESTIMATE
                # deals taken off the feed (tracker posts, listing-only links...) are not a record of anything buyable
                new_only = (Deal.source_platform != "vinted") & ~Deal.buy_url.ilike("%vinted.%") & \
                    ~Deal.buy_url.ilike("%depop.com%") & (Deal.status != "passed") & paid_for
                # The second Discord server may have a channel of the same name. The main one's record is not mixed with it: only a channel
                # that the main one has no deal of has the record it earned there. (Main ones last, so that they are the ones that stay.)
                stood_in = case((Deal.guild_name == SECOND_GUILD, 1), else_=0)
                rows = db.execute(
                    select(Deal.channel_name, func.count(Deal.id), func.sum(case((winner, 1), else_=0)), stood_in)
                    .where(Deal.ingested_at >= cutoff, Deal.owner_user_id.is_(None), new_only)
                    .group_by(Deal.channel_name, stood_in).order_by(stood_in.desc())
                ).all()
                self._stats = {name: (int(n or 0), int(w or 0)) for name, n, w, _ in rows}
                whose = {name: second for name, _, _, second in rows}
                self._shop_stats = self._read_shop_stats(db, cutoff, winner)
                profits: dict[str, list[float]] = {}
                fast_w: dict[str, int] = {}
                high_w: dict[str, int] = {}
                for name, profit, best_net, sold_30d, second in db.execute(
                    select(Deal.channel_name, Deal.net_profit_gbp, Deal.best_exit_net_gbp, Deal.sold_30d_count, stood_in)
                    .where(Deal.ingested_at >= cutoff, Deal.owner_user_id.is_(None), new_only, winner)
                ).all():
                    if second == whose.get(name):
                        eff_net = float(best_net if best_net is not None else (profit or 0.0))
                        profits.setdefault(name, []).append(float(profit or 0))
                        if (sold_30d or 0) >= 3:
                            fast_w[name] = fast_w.get(name, 0) + 1
                            if eff_net >= 30.0:
                                high_w[name] = high_w.get(name, 0) + 1
                self._winner_profit = {
                    name: round(sorted(v)[len(v) // 2], 2) for name, v in profits.items() if v
                }
                self._fast_winners = fast_w
                self._high_value_winners = high_w
                used = db.execute(
                    select(Deal.channel_name, func.count(Deal.id), stood_in)
                    .where(Deal.ingested_at >= cutoff, Deal.owner_user_id.is_(None), Deal.status != "passed",
                           (Deal.source_platform == "vinted") | Deal.buy_url.ilike("%vinted.%")
                           | Deal.buy_url.ilike("%depop.com%"))
                    .group_by(Deal.channel_name, stood_in).order_by(stood_in.desc())
                ).all()
                self._second_hand = {name: int(n or 0) for name, n, second in used if second == whose.get(name, second)}
        except Exception:
            pass
        self._cache.clear()

    @staticmethod
    def _read_shop_stats(db: Session, cutoff: datetime, winner) -> dict[str, tuple[int, int]]:
        """A shop we watch proves itself on different products it had priced on eBay. The restock of something already known
        costs no search and says nothing about how well its own finds do."""
        seen: dict[str, tuple[set, set]] = {}
        for name, title, won in db.execute(
                select(Deal.channel_name, Deal.title, winner)
                .where(Deal.ingested_at >= cutoff, Deal.owner_user_id.is_(None), Deal.status != "passed", Deal.guild_name != SECOND_GUILD,
                       Deal.price_basis != ASK_ESTIMATE, Deal.channel_name.like("shop-%"), ~Deal.model_used.like("Saved price%"), Deal.stock_urgency != "Hot list")):
            if shop := shop_bucket(name):
                products, winners = seen.setdefault(shop, (set(), set()))
                products.add(title.lower())
                if won:
                    winners.add(title.lower())
        return {shop: (len(products), len(winners)) for shop, (products, winners) in seen.items()}

    def stats(self, name: str) -> tuple[int, int]:
        return self._stats.get(name, (0, 0))

    def is_proven(self, name: str) -> bool:
        """Earns the AI budget first: the online-flips channel, or 2+ new-item winners at a 5%+ win rate.

        Channels with 10+ analysed posts, 0 fast winners, 0 £30+ winners, and median winner profit below
        the profit bar (e.g. slow low-margin clothing) stay watched but do not drain the 60% reserve.
        """
        if is_focus_channel(name):
            return True
        if skip_words(name):
            return False  # a channel we skip by name (trackers, footwear...) never earns the AI budget
        shop = shop_bucket(name)
        analysed, winners = self._shop_stats.get(shop, (0, 0)) if shop else self.stats(name)
        if not (winners >= PROVEN_WINNERS and winners >= analysed * PROVEN_WIN_RATE):
            return False
        if not shop and analysed >= 10:
            med = self._winner_profit.get(name)
            fast = self._fast_winners.get(name, 0)
            high = self._high_value_winners.get(name, 0)
            if med is not None and med < float(self.min_profit()) and fast == 0 and high == 0:
                return False
        return True

    @property
    def any_proven(self) -> bool:
        return any(self.is_proven(name) for name in self._stats)

    def decide(self, channel_id: str, name: str, category: str = "") -> tuple[bool, str]:
        override = self._overrides.get(str(channel_id))
        if override == "watch":
            return True, "watched by admin"
        if override == "skip":
            return False, "skipped by admin"
        if time.monotonic() - self._refreshed > REFRESH_SECONDS:
            self.refresh()
        key = f"{channel_id}|{name}|{category}"
        if key not in self._cache:
            if len(self._cache) > 5000:
                self._cache.clear()
            analysed, winners = self.stats(name)
            if is_focus_channel(name, category):
                self._cache[key] = (True, "priority channel (your pick): always watched, AI first"
                                    if is_priority_channel(name) else
                                    "focus channel (online flips): always watched, AI first")
                return self._cache[key]
            watch, reason = score_channel(name, category, produced_deals=winners > 0)
            never_prune = bool(channel_tokens(name, category) & NEVER_PRUNE_TOKENS)
            rate = winners / analysed if analysed else 0.0
            if watch and self.is_proven(name):
                reason = (f"proven: {winners}/{analysed} new-item deals £{self.min_profit():.0f}+ "
                          f"({rate:.0%}) in {HISTORY_DAYS} days")
            elif watch and winners:
                reason = f"{winners}/{analysed} deals £{self.min_profit():.0f}+ in {HISTORY_DAYS} days"
            if watch and not never_prune and analysed >= PRUNE_AFTER and rate < PRUNE_WIN_RATE:
                watch = False
                reason = f"no £{self.min_profit():.0f}+ win rate ({winners}/{analysed}): free eBay check only"
            self._cache[key] = (watch, reason)
        return self._cache[key]

    def free_watch_only(self, channel_id: str, name: str, category: str = "") -> bool:
        """Skipped for its record (not its name): keep an eye on it with the free eBay check instead."""
        watch, reason = self.decide(channel_id, name, category)
        return not watch and reason.startswith("no £")

    def should_watch(self, channel_id: str, name: str, category: str = "") -> bool:
        return (not self.enabled) or self.decide(channel_id, name, category)[0]

    # -- catalogue from the forwarder ----------------------------------------------------------------------
    def store_catalogue(self, guild: str, channels: list[dict[str, Any]]) -> int:
        now = datetime.now(timezone.utc)
        stored = 0
        with self.session_factory() as db:
            existing = {row.id: row for row in db.execute(select(DiscordChannel)).scalars()}
            for ch in channels[:3000]:
                cid = str(ch.get("id") or "")[:32]
                if not cid.isdigit():
                    continue
                row = existing.get(cid)
                if row is None:
                    row = DiscordChannel(id=cid, override="")
                    db.add(row)
                row.name = str(ch.get("name") or "")[:120]
                row.category = str(ch.get("category") or "")[:120]
                row.guild = (guild or "")[:120]
                row.position = int(ch.get("position") or 0)
                row.last_seen = now
                stored += 1
            db.commit()
        self.refresh()
        return stored

    def set_override(self, channel_id: str, mode: str) -> bool:
        mode = mode if mode in ("watch", "skip") else ""
        with self.session_factory() as db:
            row = db.get(DiscordChannel, str(channel_id))
            if row is None:
                return False
            row.override = mode
            db.commit()
        self.refresh()
        return True

    def catalogue(self) -> list[dict[str, Any]]:
        with self.session_factory() as db:
            rows = db.execute(select(DiscordChannel).order_by(DiscordChannel.category, DiscordChannel.position)).scalars().all()
            newest: dict[str, datetime] = {}  # when the forwarder last sent each server's channel list
            for row in rows:
                newest[row.guild] = max(newest.get(row.guild, row.last_seen), row.last_seen)
            out = []
            for row in rows:
                watch, reason = self.decide(row.id, row.name, row.category)
                hidden, gone = is_hidden(row.name), row.last_seen < newest[row.guild] - timedelta(days=1)
                if hidden or gone:  # it cannot post, so it is not one of the channels being watched
                    watch, reason = False, "hidden: the Discord account may not open it" if hidden else "gone: no longer in the server's channel list"
                analysed, winners = self.stats(row.name)
                out.append({"id": row.id, "name": row.name, "category": row.category, "watch": watch,
                            "reason": reason, "override": row.override, "analysed": analysed, "winners": winners,
                            "fast_winners": self._fast_winners.get(row.name, 0),
                            "high_value_winners": self._high_value_winners.get(row.name, 0),
                            "win_rate": round(winners / analysed, 3) if analysed else None,
                            "median_win_profit": self._winner_profit.get(row.name),
                            "second_hand": self._second_hand.get(row.name, 0), "hidden": hidden, "gone": gone,
                            "last_seen": row.last_seen.replace(tzinfo=timezone.utc).isoformat(timespec="minutes"),
                            "proven": self.is_proven(row.name) and watch})
            return out

    def scorecard(self, limit: int = 60) -> list[dict[str, Any]]:
        """Channels with a record, best first: proven, then win rate, then winners."""
        rows = [c for c in self.catalogue() if c["analysed"] or c["second_hand"] or c["proven"]]
        rows.sort(key=lambda c: (c["proven"], c["win_rate"] or 0, c["winners"], c["analysed"]), reverse=True)
        return rows[:limit]

    def busiest_skipped(self, received: dict[str, int], limit: int = 30) -> list[dict[str, Any]]:
        """Skipped channels that post the most (posts since the last restart): candidates to switch on by hand."""
        rows = [{**c, "posts": received.get(str(c["id"]), 0)} for c in self.catalogue() if not c["watch"]]
        rows = [r for r in rows if r["posts"]]
        rows.sort(key=lambda r: r["posts"], reverse=True)
        return rows[:limit]

    def summary(self) -> dict[str, Any]:
        cat = self.catalogue()
        return {
            "enabled": self.enabled,
            "channels_known": len(cat),
            "watching": sum(1 for c in cat if c["watch"]),
            "skipped": sum(1 for c in cat if not c["watch"] and not c["hidden"] and not c["gone"]),
            "hidden": sum(1 for c in cat if c["hidden"]),
            "gone": sum(1 for c in cat if c["gone"] and not c["hidden"]),
            "proven": sum(1 for c in cat if c["proven"]),
            "with_winners": sum(1 for c in cat if c["winners"]),
            "free_watch_only": sum(1 for c in cat if c["reason"].startswith("no £")),
        }

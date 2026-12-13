"""Decide which Discord channels are worth paying AI for: flips, releases and deals, never shoes or chat.

Every forwarded post costs money to analyse, and the server has hundreds of channels. A channel is watched when
its name or category says it carries resellable deals (flips, releases, restocks, price errors, TCG, LEGO,
clothing brands, UK retailers...), or when it has already produced qualifying deals. Anything about shoes,
tickets, chat, rules/info, giveaways or non-UK regions is skipped. The admin can force any channel either way.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Deal, DiscordChannel

TOKEN_RE = re.compile(r"[a-z0-9]+")

# Whole tokens (after splitting on anything that isn't a letter/digit). A match in the channel OR its category skips it.
SKIP_TOKENS = {
    # footwear
    "shoe", "shoes", "sneaker", "sneakers", "trainer", "trainers", "footwear", "kicks", "nike", "jordan", "jordans",
    "dunk", "dunks", "yeezy", "yeezys", "adidas", "asics", "newbalance", "nb", "snkrs", "footlocker", "jd", "slides",
    "crocs", "salomon", "hoka", "ugg", "uggs",
    # tickets / events
    "ticket", "tickets", "ticketing", "concert", "concerts", "gig", "gigs", "festival", "festivals", "event", "events",
    "presale", "presales",
    # talk, admin, meta
    "chat", "chats", "general", "offtopic", "lounge", "talk", "discussion", "discussions", "questions", "question",
    "help", "support", "success", "successes", "wins", "checkouts", "feedback", "suggestions", "suggestion", "rules",
    "announcement", "announcements", "news", "updates", "welcome", "info", "information", "faq", "faqs", "guide",
    "guides", "tutorial", "tutorials", "verify", "verification", "roles", "role", "staff", "mod", "mods",
    "moderator", "admin", "logs", "log", "bot", "bots", "commands", "cmds", "memes", "meme", "media", "pics",
    "introductions", "intros", "giveaway", "giveaways", "polls", "vouches", "vouch", "partners", "partnership",
    "sponsors", "affiliates", "tickets", "ticket", "music", "voice", "vc", "afk", "staffchat", "invites", "boosters",
    "leaderboard", "levels", "booking", "bookings", "calendar", "schedule", "results", "testimonials", "reviews",
    # not this business
    "crypto", "nft", "nfts", "stocks", "forex", "trading212", "betting", "bets", "bet", "casino", "gambling",
    "matched", "food", "takeaway", "travel", "flights", "holidays", "cashback", "surveys", "bank", "banking",
    "referrals", "referral",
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
    "monitors", "alert", "alerts", "instore", "finds", "freebies", "lowest",
    # collectables
    "tcg", "pokemon", "cards", "card", "singles", "sealed", "unsealed", "bulk", "booster", "boosters", "etb",
    "onepiece", "yugioh", "mtg", "magic", "lorcana", "topps", "panini", "graded", "psa", "cgc", "slabs", "lego",
    "minifig", "minifigs", "minifigures", "funko", "toys", "toy", "collectibles", "collectables", "hotwheels",
    "squishmallows", "jellycat", "warhammer", "figures",
    # clothing (not shoes)
    "ralph", "lauren", "polo", "outerwear", "jackets", "coats", "vintage", "designer", "clothing", "clothes",
    "streetwear", "stussy", "carhartt", "patagonia", "northface", "tnf", "arcteryx", "barbour", "stoneisland",
    "moncler", "supreme", "palace", "corteiz", "trapstar",
    # marketplaces / UK retail
    "vinted", "ebay", "depop", "amazon", "argos", "currys", "smyths", "tesco", "asda", "sainsburys",
    "johnlewis", "selfridges", "costco", "aldi", "lidl", "bm", "homebargains", "tkmaxx", "zavvi", "hmv",
    "ebuyer", "boxcouk", "retail",
    # tech
    "tech", "electronics", "iphone", "iphones", "apple", "ipad", "macbook", "samsung", "pixel", "console",
    "consoles", "ps5", "playstation", "xbox", "nintendo", "switch", "gpu", "gpus", "dyson", "ninja", "airpods",
}

HISTORY_DAYS = 30


def channel_tokens(*parts: str) -> set[str]:
    tokens: set[str] = set()
    for part in parts:
        low = (part or "").lower()
        words = TOKEN_RE.findall(low)
        tokens.update(words)
        # joined pairs so "price-error", "new-balance", "north-face", "john-lewis", "one-piece" match too
        tokens.update(a + b for a, b in zip(words, words[1:]))
    return tokens


def score_channel(name: str, category: str = "", *, produced_deals: bool = False) -> tuple[bool, str]:
    """(watch?, short reason) from the channel's name and category alone."""
    name_tokens = channel_tokens(name)
    cat_tokens = channel_tokens(category)
    skip = sorted((name_tokens | cat_tokens) & SKIP_TOKENS)
    if skip:
        return False, f"skip: {', '.join(skip[:3])}"
    hits = sorted((name_tokens | cat_tokens) & WATCH_TOKENS)
    if hits:
        return True, f"deals: {', '.join(hits[:3])}"
    if produced_deals:
        return True, "has produced qualifying deals"
    return False, "no deal signal in name"


class ChannelPicker:
    """Watch decisions for every channel, with admin overrides and per-channel deal history."""

    def __init__(self, session_factory: sessionmaker[Session], enabled: bool = True) -> None:
        self.session_factory = session_factory
        self.enabled = enabled
        self._overrides: dict[str, str] = {}
        self._producing: set[str] = set()
        self._cache: dict[str, tuple[bool, str]] = {}
        self.refresh()

    def refresh(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)
        try:
            with self.session_factory() as db:
                self._overrides = {
                    row.id: row.override
                    for row in db.execute(select(DiscordChannel).where(DiscordChannel.override != "")).scalars()
                }
                self._producing = set(
                    db.execute(
                        select(Deal.channel_name)
                        .where(Deal.qualified.is_(True), Deal.ingested_at >= cutoff, Deal.owner_user_id.is_(None))
                        .group_by(Deal.channel_name)
                        .having(func.count(Deal.id) >= 1)
                    ).scalars()
                )
        except Exception:
            pass
        self._cache.clear()

    def decide(self, channel_id: str, name: str, category: str = "") -> tuple[bool, str]:
        override = self._overrides.get(str(channel_id))
        if override == "watch":
            return True, "watched by admin"
        if override == "skip":
            return False, "skipped by admin"
        key = f"{channel_id}|{name}|{category}"
        if key not in self._cache:
            if len(self._cache) > 5000:
                self._cache.clear()
            self._cache[key] = score_channel(name, category, produced_deals=name in self._producing)
        return self._cache[key]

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
            out = []
            for row in rows:
                watch, reason = self.decide(row.id, row.name, row.category)
                out.append({"id": row.id, "name": row.name, "category": row.category, "watch": watch,
                            "reason": reason, "override": row.override})
            return out

    def summary(self) -> dict[str, Any]:
        cat = self.catalogue()
        return {
            "enabled": self.enabled,
            "channels_known": len(cat),
            "watching": sum(1 for c in cat if c["watch"]),
            "skipped": sum(1 for c in cat if not c["watch"]),
        }

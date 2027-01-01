"""On/off switches for every deal source and alert channel, set by the admin on the Settings page (also shown on Integrations).

Each switch is a boolean on the shared Settings object, so the code that reads ``settings.deal_feeds_enabled`` and
friends sees a change at once. A switch the admin has never touched keeps its .env / default value.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import SourceSwitch
from app.services.raffles import LONDON
from app.services.search_guard import DISCORD, HOTUKDEALS, REDDIT, WEEKLY_CHECK
from app.services.shop_list import MERCHANT_FEEDS, SHOPS, shop_channel

logger = logging.getLogger("resell-intel.sources")


FEEDS, SHOP_GROUP, WATCH, ALERTS = "Discord and deal feeds", "UK shops, each read once an hour", "Watchlist", "Where alerts go"
DROPS = "Drop calendar, what goes on sale at a set time"


@dataclass(frozen=True)
class Source:
    key: str  # the Settings attribute
    label: str
    help: str
    needs: str = ""  # Settings attributes that must be filled in before it can run ("a,b")
    group: str = FEEDS
    channel: str = ""  # the channel name its eBay searches are counted under ("" = it makes none)


def _shop_source(shop) -> Source:
    return Source(shop.setting, shop.name, shop.sells, group=SHOP_GROUP, channel=shop_channel(shop.name, "new"))


SOURCES: tuple[Source, ...] = (
    Source("discord_posts_enabled", "Discord channels", "Everything the forwarder sends in. Off means no Discord post is read at all, "
           "not even for your watchlist.", channel=DISCORD),
    Source("second_server_live", "Second Discord server deals (live)", "Forward posts from the second Discord server into the app for eBay checks and alerts "
           "while still counting and comparing both servers in the background. Uses the same caps and rules.", "second_server"),
    Source("second_server_stands_in", "Second Discord server as a stand-in", "Only while your main server sends nothing: the second server's posts become deals and "
           "alerts, by the same rules and within the same daily searches. Once the main one is back they are only counted again.", "second_server"),
    Source("deal_feeds_enabled", "HotUKDeals product feeds", "The public feeds for LEGO, Pokémon, consoles and so on, read hourly. "
           "Off also stops trending.", channel=HOTUKDEALS),
    Source("deal_feed_trending", "HotUKDeals trending", "The deals the site's users are voting up right now, read every 15 minutes.",
           channel="hotukdeals-trending-deals"),
    Source("topps_launches_enabled", "Topps UK launches", "Topps' own public list of hobby box draws, checked every 5 minutes. Most draws "
           "are open for one hour.", channel="topps-uk-launches"),
    Source("radar_feed_enabled", "Release radar", "Upcoming releases from the daily research list."),
    Source("drop_superrare_enabled", "Super Rare Games drops", "Numbered Switch and PlayStation games, about 4,000 of each, on their page a week before the sale. "
           "One small list an hour. No searches.", group=DROPS),
    Source("drop_mattel_enabled", "Mattel Creations UK drops", "Red Line Club cars, Skullector dolls, Elite 64 and what the shop rations per customer. "
           "One small list an hour. No searches.", group=DROPS),
    Source("drop_research_enabled", "Drops from the research list", "Dates the daily research finds, such as Black Library's special editions. Needs the release "
           "radar on. No searches.", group=DROPS),
    Source("drop_topps_enabled", "Topps UK release dates", "The day a Topps release opens, from the Release Calendar posts in Discord, and the hour when a member "
           "has typed it. A reminder the evening before and 15 minutes before. No searches.", group=DROPS),
    Source("reddit_enabled", "Reddit (official API)", "New posts in the subreddits you list. Needs your own free Reddit API keys.", "reddit_client_id,reddit_client_secret",
           channel=REDDIT),
    Source("affiliate_feeds_enabled", "Retailers' affiliate feeds", "The product files that Currys, Argos, John Lewis, Very, Zavvi and others give their "
           "affiliates (Awin and similar). Prices 30% under other shops go on to an eBay check, within the shops' daily share. Needs your own feed address.",
           "affiliate_feed_urls", channel=shop_channel(MERCHANT_FEEDS, "new")),
    *(_shop_source(shop) for shop in SHOPS),
    Source("shop_watch_magicmadhouse", "Magic Madhouse", "New product pages, checked against your watchlist only (its public list has no prices).",
           group=SHOP_GROUP),
    Source("watchlist_enabled", "Watchlist alerts", "Instant alerts when a post matches something on a watchlist.", group=WATCH),
    Source("auto_watch_enabled", "Auto-watchlist", "High Priority deals that sell 10+ in 30 days are watched for you, and leave after 30 days "
           "without a fresh win. Uses no extra searches.", group=WATCH),
    Source("weekly_sweep_enabled", "Weekly release check", "Prices up to 18 current LEGO, sealed card and collectible releases a week and watches "
           "the ones selling well above retail. Needs the auto-watchlist on.", group=WATCH, channel=WEEKLY_CHECK),
    Source("retiring_lego_enabled", "Retiring LEGO sets", "LEGO's own list of sets it is about to stop making, read once a week. Each is watched at 30% off its UK "
           "retail price, and the page Long-term holds says which are worth keeping and why. Uses no searches. Needs the auto-watchlist on.", group=WATCH),
    Source("auctions_enabled", "eBay auctions from your saved searches", "Reads the saved-search e-mails eBay sends you and tells you which auctions are well under what the "
           "item sells for. Free: no searches, no AI.", group=WATCH),
    Source("apify_auctions_enabled", "eBay auction check (Apify)", "Looks for auctions ending in the next 24 hours for the best products on your watchlist, inside a daily cap you set "
           "under Auctions. Uses part of the 1,200 Apify results a month, never an eBay search. Needs an Apify token.", "apify_token", WATCH),
    Source("telegram_alerts_enabled", "Telegram alerts", "Deal alerts in your Telegram chat.", "telegram_bot_token,telegram_chat_id", ALERTS),
    Source("discord_alerts_enabled", "Discord webhook alerts", "Deal alerts in your own Discord server.", "discord_webhook_url", ALERTS),
)
KEYS = {s.key for s in SOURCES}
# All the switches there were before the page began to say which ones it shows (23 Dec 2026)
FIRST_SOURCES = {"deal_feeds_enabled", "deal_feed_trending", "shop_watch_totalcards", "shop_watch_magicmadhouse", "reddit_enabled",
                 "watchlist_enabled", "telegram_alerts_enabled", "discord_alerts_enabled"}


def apply_switches(session_factory: sessionmaker[Session], settings: Settings) -> dict[str, bool]:
    """Write the admin's saved switches onto the live Settings. Returns them."""
    saved: dict[str, bool] = {}
    try:
        with session_factory() as db:
            for row in db.execute(select(SourceSwitch)).scalars():
                if row.key in KEYS:
                    saved[row.key] = bool(row.enabled)
    except Exception as exc:
        logger.warning("Could not load the source switches: %s", exc)
    for key, value in saved.items():
        setattr(settings, key, value)
    return saved


def save_switches(session_factory: sessionmaker[Session], settings: Settings, wanted: dict[str, bool]) -> list[str]:
    """Store each switch and apply it. Returns the keys whose value changed."""
    changed = []
    with session_factory() as db:
        for key, value in wanted.items():
            if key not in KEYS:
                continue
            if bool(getattr(settings, key, False)) != bool(value):
                changed.append(key)
            row = db.get(SourceSwitch, key)
            if row is None:
                row = SourceSwitch(key=key)
                db.add(row)
            row.enabled = bool(value)
            setattr(settings, key, bool(value))
        db.commit()
    return changed


def shops_paused(state) -> dict[str, float]:
    return {key: until for name in ("shop_watch", "drop_calendar") if (reader := getattr(state, name, None)) is not None for key, until in reader.paused().items()}


def source_status(settings: Settings, guard=None, paused: dict[str, float] | None = None) -> list[dict]:
    """The switches in their groups: [{"name", "sources": [...]}]. With the search guard, each says how many eBay searches
    it has used today (None for a source that makes none). ``paused``: switch -> until when that shop is left alone."""
    groups: dict[str, list[dict]] = {}
    for s in SOURCES:
        missing = [n for n in s.needs.split(",") if n and not getattr(settings, n, "")]
        groups.setdefault(s.group, []).append({
            "key": s.key, "label": s.label, "help": s.help, "enabled": bool(getattr(settings, s.key, False)),
            "paused": datetime.fromtimestamp(paused[s.key], LONDON).strftime("%a %H:%M") if s.key in (paused or {}) else "",
            "ready": not missing, "needs_keys": bool(s.needs),
            "searches": guard.used_by(s.channel) if guard is not None and s.channel else None})
    return [{"name": name, "sources": rows, "on": sum(1 for r in rows if r["enabled"])} for name, rows in groups.items()]

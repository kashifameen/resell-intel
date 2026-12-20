"""On/off switches for every deal source and alert channel, set by the admin on the Integrations page.

Each switch is a boolean on the shared Settings object, so the code that reads ``settings.deal_feeds_enabled`` and
friends sees a change at once. A switch the admin has never touched keeps its .env / default value.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import SourceSwitch

logger = logging.getLogger("resell-intel.sources")


@dataclass(frozen=True)
class Source:
    key: str  # the Settings attribute
    label: str
    help: str
    needs: str = ""  # Settings attributes that must be filled in before it can run ("a,b")


SOURCES: tuple[Source, ...] = (
    Source("deal_feeds_enabled", "HotUKDeals product feeds", "The public feeds for LEGO, Pokémon, consoles and so on, read hourly."),
    Source("deal_feed_trending", "HotUKDeals trending", "The deals the site's users are voting up right now, read every 15 minutes."),
    Source("shop_watch_totalcards", "Total Cards: new products and restocks", "The shop's own public product list, read hourly."),
    Source("shop_watch_magicmadhouse", "Magic Madhouse: new product pages", "New pages in the shop's sitemap. Checked against your watchlist only (the sitemap has no prices)."),
    Source("reddit_enabled", "Reddit (official API)", "New posts in the subreddits you list. Needs your own free Reddit API keys.", "reddit_client_id,reddit_client_secret"),
    Source("watchlist_enabled", "Watchlist alerts", "Instant alerts when a post matches something on a watchlist."),
    Source("telegram_alerts_enabled", "Telegram alerts", "Deal alerts in your Telegram chat.", "telegram_bot_token,telegram_chat_id"),
    Source("discord_alerts_enabled", "Discord webhook alerts", "Deal alerts in your own Discord server.", "discord_webhook_url"),
)
KEYS = {s.key for s in SOURCES}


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


def source_status(settings: Settings) -> list[dict]:
    rows = []
    for s in SOURCES:
        missing = [n for n in s.needs.split(",") if n and not getattr(settings, n, "")]
        rows.append({"key": s.key, "label": s.label, "help": s.help, "enabled": bool(getattr(settings, s.key, False)),
                     "ready": not missing, "needs_keys": bool(s.needs)})
    return rows

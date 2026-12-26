"""LEGO sets that are about to retire, from LEGO's own UK page, put on the watchlist at 30% off their UK retail price.

lego.com lists the sets it is about to stop making ("LEGO Sets Retiring Soon", about 100 on five pages on 24 Dec 2026), each
with its set number, its UK retail price and today's price. Its robots.txt allows the page and it answers an honest reader. We
read it once a week, a page every quarter of a minute, and nothing else of the site. No paid search is used.

Every set from ``retiring_lego_min_rrp_gbp`` up gets a watchlist entry of its own (services/auto_watch.py, source "retiring"):
from then on any Discord post, deal feed, shop list or merchant feed that has it at 30% off or better sets off an alert, with
no eBay search and no AI. The entry stays for four months after LEGO last named the set, because other shops clear theirs
later. It is one to hold until it has sold out everywhere, so the alert says so and promises no profit. What each set is, and why
it is or is not worth keeping for years, is on "Long-term holds" (services/long_holds.py), which asks ``known`` for the sets.

If LEGO ever refuses this server, the daily research list can bring the sets instead: ``{"retiring": [{"number": "75367",
"title": "Venator", "rrp_gbp": 559.99}]}`` beside its releases (services/release_radar.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.models import WatchItem
from app.services.product_key import product_key
from app.services.watchlist import CHEAPER

logger = logging.getLogger("resell-intel.retiring-lego")

LIST_URL = "https://www.lego.com/en-gb/categories/last-chance-to-buy"
PAGE_URL = "https://www.lego.com/en-gb/product/{slug}"
USER_AGENT = "shop-stock-reader/1.0 (personal stock tracker; one short list a week)"
CHANNEL = "lego-retiring-soon"
EVERY = timedelta(days=7)
AGAIN_AFTER_FAILURE = timedelta(days=1)
REFUSED = timedelta(days=7)
PAUSE_SECONDS = 15.0
MAX_PAGES, MAX_BYTES, MAX_IMPORTED = 12, 6_000_000, 200
LISTED_FOR = timedelta(days=30)  # so long LEGO's own price for a set counts for more than a research list's
_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_NUMBER_RE = re.compile(r"\d{4,6}")


@dataclass(frozen=True)
class RetiringSet:
    number: str
    title: str
    rrp: float
    seen: datetime  # when it was last named as retiring
    by_lego: bool  # on LEGO's own list, not only on a research list
    price: float | None = None  # what LEGO asked for it then
    url: str = ""
    in_stock: bool = False
    gone: datetime | None = None  # when LEGO's list was read and did not name it any more


def _when(text: str) -> datetime:
    when = datetime.fromisoformat(text)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _pounds(price: Any) -> float | None:
    pence = price.get("centAmount") if isinstance(price, dict) else None
    return round(pence / 100, 2) if isinstance(pence, int) and not isinstance(pence, bool) and pence > 0 else None


def _plain(text: Any) -> str:
    return " ".join(re.sub(r"[®™©]", " ", str(text or "")).split())


def set_title(number: str, name: str, theme: str = "") -> str:
    """"LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser": the words shops use, with the number."""
    theme, name = re.sub(r"^lego\s+", "", _plain(theme), flags=re.IGNORECASE), re.sub(r"^lego\s+", "", _plain(name), flags=re.IGNORECASE)
    return " ".join(part for part in ("LEGO", "" if theme.lower() in ("", "other", "lego") else theme, number, name) if part)[:200]


def parse_page(page: str) -> tuple[list[dict[str, Any]], int]:
    """([{number, title, rrp, price, url, image, in_stock}], how many pages there are). ValueError when it is not that list."""
    found = _DATA_RE.search(page or "")
    try:
        state = json.loads(found[1])["props"]["pageProps"]["__APOLLO_STATE__"] if found else None
    except (ValueError, KeyError, TypeError):
        state = None
    if not isinstance(state, dict):
        raise ValueError("not LEGO's list")
    pages = next((v["pagination"].get("totalPages") for v in state.values()
                  if isinstance(v, dict) and v.get("__typename") == "ProductListingPage" and isinstance(v.get("pagination"), dict)), None)
    out = []
    for row in state.values():
        if not isinstance(row, dict) or row.get("__typename") != "SingleVariantProduct":
            continue
        ref = (row.get("variant") or {}).get("__ref") if isinstance(row.get("variant"), dict) else None
        variant = state.get(ref) if isinstance(ref, str) else None
        attributes = variant.get("attributes") if isinstance(variant, dict) else None
        if not isinstance(attributes, dict) or not isinstance(variant.get("price"), dict) or variant["price"].get("currencyCode") != "GBP":
            continue
        if not any(isinstance(f, dict) and f.get("key") == "retiringSoon" for f in attributes.get("featuredFlags") or []):
            continue  # a set the page only recommends
        number, slug, price = str(row.get("productCode") or ""), str(row.get("slug") or ""), _pounds(variant["price"])
        rrp = _pounds(variant.get("listPrice")) or price
        if not _NUMBER_RE.fullmatch(number) or not re.fullmatch(r"[a-z0-9-]{3,200}", slug) or not price or not rrp:
            continue
        theme = (row.get("brandCategory") or {}).get("name") if isinstance(row.get("brandCategory"), dict) else ""
        out.append({"number": number, "title": set_title(number, row.get("name"), theme), "rrp": max(rrp, price), "price": price,
                    "url": PAGE_URL.format(slug=slug), "in_stock": attributes.get("availabilityStatus") == "E_AVAILABLE"})
    return out, pages if isinstance(pages, int) and pages > 0 else 1


def imported(items: Any) -> list[dict[str, Any]]:
    """The same from a research list: only entries with a set number and a believable UK price."""
    out = []
    for item in items[:MAX_IMPORTED] if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        number, rrp = str(item.get("number") or "").strip(), item.get("rrp_gbp")
        if _NUMBER_RE.fullmatch(number) and isinstance(rrp, (int, float)) and not isinstance(rrp, bool) and 5 <= rrp <= 1000:
            out.append({"number": number, "title": set_title(number, item.get("title"), item.get("theme")), "rrp": round(float(rrp), 2)})
    return out


class RetiringLego:
    def __init__(self, settings, auto_watch, watchlist, http_client: httpx.AsyncClient | None = None,
                 now=lambda: datetime.now(timezone.utc)) -> None:
        self.settings, self.auto_watch, self.watchlist, self.http_client, self._now = settings, auto_watch, watchlist, http_client, now
        self.stats: Counter = Counter()
        self.last_error = ""
        self._task: asyncio.Task | None = None
        self.path = Path(settings.version_file_path).with_name("retiring_lego.json")
        self.state: dict[str, Any] = {"next": "", "read_at": "", "sets": 0, "told": {}, "listed": [], "known": {}}
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.state.update({k: saved[k] for k in self.state if isinstance(saved.get(k), type(self.state[k]))})
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.state), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not save when LEGO's list was read: %s", exc)

    def due(self) -> bool:
        return bool(self.settings.retiring_lego_enabled and self.settings.auto_watch_enabled) and self.state["next"] <= self._now().isoformat()

    async def _read(self) -> list[dict[str, Any]]:
        """Every page of the list, or [] when any of them could not be read: half a list is no list."""
        client = self.http_client or httpx.AsyncClient(timeout=30.0)
        sets: dict[str, dict[str, Any]] = {}
        page, pages = 1, 1
        try:
            while page <= min(pages, MAX_PAGES):
                if page > 1 and self.http_client is None:
                    await asyncio.sleep(PAUSE_SECONDS)
                resp = await client.get(LIST_URL, params={"page": page} if page > 1 else None, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
                if resp.status_code != 200 or len(resp.content) > MAX_BYTES:
                    self.last_error = f"answered {resp.status_code}"
                    self.stats["refused"] += 1
                    if resp.status_code in (401, 403, 429, 451):
                        self.state["next"] = (self._now() + REFUSED).isoformat()
                    return []
                rows, pages = await asyncio.to_thread(parse_page, resp.text)
                sets.update((row["number"], row) for row in rows)
                page += 1
        except (httpx.HTTPError, ValueError) as exc:
            self.last_error = str(exc)[:80] if isinstance(exc, ValueError) else exc.__class__.__name__
            self.stats["failed"] += 1
            return []
        finally:
            if self.http_client is None:
                await client.aclose()
        self.last_error = "" if sets else "the list was empty"
        return list(sets.values())

    async def poll(self) -> int:
        """Read the list and bring the watchlist up to date. Returns how many sets were added."""
        self.state["next"] = (self._now() + AGAIN_AFTER_FAILURE).isoformat()
        sets = await self._read()
        added = 0
        if sets:
            self.state.update(read_at=self._now().isoformat(timespec="seconds"), next=(self._now() + EVERY).isoformat(), sets=len(sets), listed=[s["number"] for s in sets])
            self.stats["read"] += 1
            self._remember(sets, True)
            added = await self.take_in(sets)
            await self._on_offer_now(self._worth_it(sets))
        self._save()
        return added

    def _worth_it(self, sets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [s for s in sets if s["rrp"] >= self.settings.retiring_lego_min_rrp_gbp and product_key(s["title"]) == f"lego:{s['number']}"]

    def _remember(self, sets: list[dict[str, Any]], by_lego: bool, seen: str = "") -> None:
        """What each set is, for as long as somebody may still have one: a set leaves LEGO's list the day it has sold out."""
        for s in self._worth_it(sets):
            before = self.state["known"].get(s["number"]) or {}
            if by_lego or not before.get("by_lego"):
                self.state["known"][s["number"]] = {"title": s["title"], "rrp": s["rrp"], "price": s.get("price"), "url": s.get("url", ""), "in_stock": bool(s.get("in_stock")),
                                                    "by_lego": by_lego, "seen": seen or self._now().isoformat(timespec="seconds")}

    def remember_watched(self, session_factory) -> int:
        """The first start with ``known``: the sets are on the watchlist already, and LEGO's list is read again only when its week is over."""
        if self.state["known"]:
            return 0
        try:
            with session_factory() as db:
                rows = db.execute(select(WatchItem).where(WatchItem.source == "retiring", WatchItem.rrp_gbp > 0)).scalars().all()
        except Exception as exc:
            logger.warning("Could not take the retiring LEGO sets from the watchlist: %s", exc.__class__.__name__)
            return 0
        for w in rows:
            number = w.product_key.removeprefix("lego:")
            self._remember([{"number": number, "title": w.note, "rrp": w.rrp_gbp}], number in self.state["listed"], (w.last_win_at or w.created_at).isoformat(timespec="seconds"))
        if self.state["known"]:
            self.state["next"] = ""  # what LEGO asks for them, and where, is on its list only: read once more now
        self._save()
        return len(self.state["known"])

    def known(self) -> dict[str, RetiringSet]:
        """Every set that was named as retiring, by its number."""
        out, listed = {}, set(self.state["listed"])
        try:
            read_at = _when(self.state["read_at"])
        except ValueError:  # not read yet
            read_at = None
        for number, row in list(self.state["known"].items()):
            try:
                seen = _when(row["seen"])
                gone = read_at if row["by_lego"] and read_at and read_at > seen and number not in listed else None
                out[number] = RetiringSet(number, row["title"], float(row["rrp"]), seen, bool(row["by_lego"]), row.get("price"), row.get("url") or "", bool(row.get("in_stock")), gone)
            except (KeyError, TypeError, ValueError):
                continue
        return out

    async def take_in(self, sets: list[dict[str, Any]]) -> int:
        added = await asyncio.to_thread(self.auto_watch.add_retiring, self._worth_it(sets))
        self.stats["added"] += added
        return added

    async def take_in_research(self, sets: list[dict[str, Any]]) -> int:
        """Sets from a research list, for when LEGO does not answer: what LEGO itself listed lately stays at LEGO's own price."""
        lately = self.state["read_at"] and datetime.fromisoformat(self.state["read_at"]) > self._now() - LISTED_FOR
        sets = [s for s in sets if not lately or s["number"] not in self.state["listed"]]
        self._remember(sets, False)
        self._save()
        return await self.take_in(sets)

    async def _on_offer_now(self, sets: list[dict[str, Any]]) -> None:
        """LEGO's own page may have them at the target price already, dozens at once in a sale: a few alerts, or one for all."""
        hits, told, before = [], self.state["told"], {}  # who was told of which set at what price. Without a user: from before it was kept for each
        users = self.watchlist.users()
        for s in sets:
            if not s.get("in_stock"):
                continue
            keys = {user: f"{user}:{s['number']}" for user in users}
            know = [user for user, key in keys.items() if (was := told.get(key, told.get(s["number"]))) and s["price"] > was * CHEAPER]
            text = f"[Embed 1]\nTitle: {s['title']}\nURL: {s['url']}\nPrice: £{s['price']:.2f}\nWas: £{s['rrp']:.2f}\nRetailer: LEGO"
            if found := self.watchlist.check(text, [s["url"]], CHANNEL, only_targets=True, not_for=know):  # "anything LEGO" does not get the whole list at its full price
                hits += found
                for hit in found:
                    key = f"{hit.user_id}:{s['number']}"
                    before[id(hit)] = key, told.get(key)
                    told[key] = s["price"]
        asks = {s["number"]: s["price"] for s in sets if s.get("in_stock")}
        for key in [key for key, price in told.items() if asks.get(key.rpartition(":")[2], 1e9) > price / CHEAPER]:
            del told[key]  # back at its full price, or gone: the next offer is news again
        for hit in await self.watchlist.send_all(hits, "LEGO"):  # not told, for it was too dear to hold: with an eBay price that has gone up since, it is news
            key, price = before[id(hit)]
            told.pop(key, None)
            if price:
                told[key] = price

    async def _loop(self) -> None:
        await asyncio.sleep(240)  # let the app settle after a restart
        while True:
            try:
                if self.due():
                    await self.poll()
            except Exception as exc:
                self.last_error = exc.__class__.__name__
                logger.warning("Reading the retiring LEGO sets failed: %s", exc)
            await asyncio.sleep(3600)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="retiring-lego")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        return {"enabled": bool(self.settings.retiring_lego_enabled), "read_at": self.state["read_at"], "sets": self.state["sets"],
                "next": self.state["next"][:16], "last_error": self.last_error, **dict(self.stats)}

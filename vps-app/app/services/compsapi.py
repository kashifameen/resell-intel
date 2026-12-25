"""eBay UK sold prices from CompsAPI (compsapi.com), a paid service with 100 free searches a month (user, 21 Dec).

The key is pasted by the admin in Settings -> Integrations, never in .env or the repo. Saving it runs a one-off test on
the same six products as the Apify comparison (6 searches), shown at /api/sold-compare. On the free plan it fills in
when Apify's allowance is out; once the account is on a paid plan (seen from the quota header) it is asked first.
"""

from __future__ import annotations

import asyncio
import calendar
import json
import logging
import time
from math import ceil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.schemas import SoldCompItem

logger = logging.getLogger("resell-intel.compsapi")

SOLD_URL = "https://api.compsapi.com/v1/sold"
ACTIVE_URL = "https://api.compsapi.com/v1/active"
FREE_QUOTA = 100
PAID_FROM = 1000  # a monthly quota this size means a paid plan
PAGE = 60  # sales per search: one search costs the same whatever the size

USAGE_URL = "https://api.compsapi.com/v1/usage"  # free call: shows a plan change straight away
REFRESH_SECONDS = 600
TRIAL_ROUND = 5  # 1-3: price and marketplace tests, 21 Dec. 4-5: how well real posts are matched
PROBES = [
    "Bose Ultra Open Wireless Bluetooth Earbuds - White", "Bose Ultra Open Wireless Bluetooth Earbuds - Moonstone Blue",
    "Ghost of Yotei PS5 Game", "SAROS PS5 Game", "Yakuza Kiwami 3 & Dark Ties PS5 Game", "Taxi Chaos 2 PS5 Game",
    "UNCHARTED: Legacy Of Thieves Collection Remastered PS5 Game", "LEGO Botanicals Wreath, Festive Home Decor Set 10340",
    "Razer BlackShark V2 X PS, Xbox, Switch & PC Wired Gaming Headset - Black", "Wahl Self Clip 360 Hair Clipper 3027079X",
    "Hot Wheels City Ultimate T-Rex Garage with 2 Toy Cars & Storage for 50+",
    "Tefal PerfectMix Cook 2L 2-in-1 Cold Blender & Soup Maker"]
PAUSE_SECONDS = {401: 3600, 403: 3600, 429: 120}


def read_sale(item: Any) -> SoldCompItem | None:
    """A sale in pounds. "price" is US dollars on every site, so a row without a pound price is never used."""
    if not isinstance(item, dict) or str(item.get("native_currency") or "").upper() != "GBP":
        return None
    try:
        price = float(item.get("native_price") or 0)
    except (TypeError, ValueError):
        return None
    try:
        units = max(1, int(item.get("units_sold") or 1))
    except (TypeError, ValueError):
        units = 1
    item_id = "".join(c for c in str(item.get("item_id") or "") if c.isdigit())
    if price <= 0 or not item_id:
        return None
    return SoldCompItem(
        marketplace="eBay UK", sold_date=str(item.get("last_sold") or "Recent")[:10],
        condition=str(item.get("condition") or "New")[:60],  # accepted offers come at the price really paid
        price_gbp=round(price, 2), title=str(item.get("title") or "")[:280],
        url=f"https://www.ebay.co.uk/itm/{item_id}", image_url=str(item.get("image_url") or item.get("image") or "")[:500], units=units)


def is_accessory(item: Any) -> bool:
    """Their AI label says it is a case, part or empty box. Its "lot" label is ignored: it calls single bundles lots."""
    label = item.get("ai") if isinstance(item, dict) else None
    return isinstance(label, dict) and label.get("kind") in ("accessory", "parts", "box_only", "digital", "replica") \
        and (label.get("confidence") or 0) >= 0.9


class SalesPage(list):
    """The sales of one search. ``all_of_them`` is False when the page was full, so that there may be more."""
    all_of_them = False


class CompsApi:
    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None, now=None) -> None:
        self.settings = settings
        self._client = http_client
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.path = Path(settings.version_file_path).with_name("compsapi_usage.json")
        self.trial_path = self.path.with_name("compsapi_trial.json")
        self.stats: dict[str, int] = {}
        self.last_error = ""
        self._paused_until = 0.0
        self._refreshed = 0.0
        self._task: asyncio.Task | None = None
        self.set_aside = lambda: 0  # searches kept for the shop watchers today (set in main.py)
        self.shops_now = lambda: 0  # how many of those they may use by now (set in main.py)
        self.lanes_aside = self.lanes_now = lambda: 0  # the same two for the resell lanes (set by services/search_guard.py)
        self.spare_used = lambda: self._load()["today"] + self._in_flight  # today's searches by weaker channels and shops (set in main.py)
        self._in_flight = 0  # asked for but not answered yet: they count as used, so posts checked together share one allowance

    @property
    def enabled(self) -> bool:
        return bool(self.settings.compsapi_key)

    @property
    def paid_plan(self) -> bool:
        return self.enabled and self._load()["paid"]

    @property
    def paused(self) -> bool:
        """Told to wait, or the key was refused: no request goes out for now."""
        return time.monotonic() < self._paused_until

    def _count(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    # ---- allowance: the searches left spread over the days until they renew ------------------------------------
    # A free key starts again on the 1st (UTC). A paid plan opened after 1 Dec 2026 renews on its billing date, while its
    # quota and used figures are both counted from the 1st: only the difference between them means anything.
    def _load(self) -> dict[str, Any]:
        now = self._now()
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        paid = data.get("paid", data.get("quota", 0) >= PAID_FROM)
        if data.get("month") != month:
            quota = data.get("quota", FREE_QUOTA)
            if paid:  # not renewed yet: what was left on the 31st still has to last until the billing date
                quota = max(0, quota - data.get("used", 0))
            data = {"month": month, "quota": quota, "used": 0, "day": day, "today": 0, "spread": data.get("spread")}
        data["paid"] = paid
        if paid and data.get("spread") != self.settings.compsapi_renewal_day:
            data.update(spread=self.settings.compsapi_renewal_day, today=0)  # a new share starts from here
        if data["day"] != day:
            data.update(day=day, today=0)
        return data

    def _record(self, resp: httpx.Response, search: bool = True) -> None:
        data = self._load()
        if search and resp.status_code == 200:  # failed searches are free
            data["used"] += 1
            data["today"] += 1
        for key, header in (("quota", "X-Quota-Monthly"), ("used", "X-Quota-Used")):
            value = resp.headers.get(header, "")
            if value.isdigit():
                data[key] = int(value)
        self._save(data)

    def _save(self, data: dict[str, Any]) -> None:
        data["paid"] = data.get("paid", False) or data["quota"] >= PAID_FROM
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not record CompsAPI usage: %s", exc)

    def renews(self) -> date:
        """The first day with a fresh quota."""
        today, day = self._now().date(), self.settings.compsapi_renewal_day if self._load()["paid"] else 1
        first = today.replace(day=1)
        if today.day >= day:
            first = (first + timedelta(days=32)).replace(day=1)
        return first.replace(day=min(day, calendar.monthrange(first.year, first.month)[1]))

    def left_today(self) -> int:
        return max(0, self._share_left() - self._in_flight)

    def _share_left(self) -> int:
        data = self._load()
        days_left = max(1, (self.renews() - self._now().date()).days)
        left = max(0, data["quota"] - data["used"])
        return min(left, max(0, int((left + data["today"]) / days_left) - data["today"]))

    def day_total(self) -> int:
        """Today's whole share: what is used plus what is left."""
        return self._share_left() + self._load()["today"]

    # On 23 Dec the whole day's share was handed out from midnight and gone by 11:00, so nothing posted in the afternoon could
    # be priced. Now it is let out by the clock to everyone but the proven channels, which may use any of it at any time.
    def released(self) -> float:
        """How much of today's share is let out by now, 0 to 1. It runs a little ahead of the clock, so a burst is not held up."""
        now = self._now()
        return min(1.0, (now.hour + now.minute / 60 + self.settings.search_head_start_hours) / 24)

    def _kept_for_proven(self) -> float:
        now = self._now()
        return self.settings.search_keep_for_proven * min(1.0, (24 - now.hour - now.minute / 60) / 4)

    def on_pace(self, *, for_shops: bool = False, for_lane: bool = False) -> int:
        """How many more searches the channels that are not proven may use between them by now. Every search counts, whoever
        made it: at any time of day, the share for the hours still to come is there for the proven ones. What the shops and the
        resell lanes may still use by now is theirs. The part only proven channels may use shrinks to nothing over the day's last four hours."""
        if not self.paid_plan:
            return 0
        total = self.day_total()
        open_to_all = total * (1 - self._kept_for_proven()) - self.settings.search_keep_for_boxes
        left = self.left_today()
        ready = ceil(self.released() * max(0.0, open_to_all) - (total - left)) - (0 if for_shops else self.shops_now()) \
            - (0 if for_lane else self.lanes_now())
        return max(0, min(left - self.settings.search_keep_for_boxes, ready))

    def spare(self, *, for_shops: bool = False, for_lane: bool = False) -> int:
        """How many more searches the weaker channels may use by now: their part of the day's share (what is not reserved for
        proven channels and hyped products), let out by the clock. A slice of it is also kept back for the shop watchers
        (``set_aside``) and a smaller one for the resell lanes (``lanes_aside``), which only they may use."""
        if not self.paid_plan:
            return 0
        part = (1 - self.settings.search_reserve_share) * self.day_total() - (0 if for_shops else self.set_aside()) \
            - (0 if for_lane else self.lanes_aside())
        # The last one let out waits for a hyped product, or whoever posts most would get them all when there are few to go round;
        # not while the weaker ones have had under a quarter of today's searches, or hyped posts would leave them none
        used = self.day_total() - self.left_today()
        waits = 1 if self.spare_used() * 4 >= used else 0
        ready = min(self.on_pace(for_shops=for_shops, for_lane=for_lane) - waits, ceil(self.released() * max(0.0, part) - self.spare_used()))
        if for_shops or for_lane:  # their own slice is there whatever the other weak channels have used, but never out of the proven ones' part
            ready = max(ready, min(self.shops_now() if for_shops else self.lanes_now(),
                                   self.left_today() - self.settings.search_keep_for_boxes - ceil(self._kept_for_proven() * self.day_total())))
        return max(0, ready)

    def has_spare(self, *, for_shops: bool = False, for_lane: bool = False) -> bool:
        """The weaker channels may be checked at once too: they have not used what is let out for them so far today."""
        return self.spare(for_shops=for_shops, for_lane=for_lane) > 0

    # ---- lookup ----------------------------------------------------------------------------------------------
    async def fetch(self, url: str, params: dict[str, str]) -> dict[str, Any] | None:
        """One request, if today's share allows it."""
        return await self._get(url, params) if self.enabled and self.left_today() > 0 else None

    async def _get(self, url: str, params: dict[str, str]) -> dict[str, Any] | None:
        if self.paused:
            return None
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        self._in_flight += 1
        try:
            try:
                resp = await self._client.get(url, headers={"X-API-Key": self.settings.compsapi_key}, params=params)
            finally:
                self._in_flight -= 1
            self._record(resp)
            if resp.status_code != 200:
                self._count(f"http_{resp.status_code}")
                self.last_error = {401: "key not accepted", 403: "key expired or blocked", 429: "limit reached"}.get(
                    resp.status_code, f"HTTP {resp.status_code}")
                self._paused_until = time.monotonic() + PAUSE_SECONDS.get(resp.status_code, 0)
                return None
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            self._count("failed")
            self.last_error = type(exc).__name__
            return None
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            self._count("bad_response")
            return None
        self._count("ok")
        self.last_error = ""
        return body

    async def _search(self, query: str) -> list[SoldCompItem] | None:
        body = await self._get(SOLD_URL, {
            "q": query[:300], "site": "UK", "native_price": "1", "condition": "new", "days": "90", "size": str(PAGE),
            "match": "strict", "ai": "1"})
        if body is None:
            return None
        found = SalesPage(c for c in (read_sale(i) for i in body["items"] if not is_accessory(i)) if c is not None)
        found.all_of_them = len(body["items"]) < PAGE  # counted before accessories and prices in dollars are left out
        return found

    async def sold_comps(self, query: str) -> list[SoldCompItem] | None:
        """Recent UK sales of new items, or None when off, out of today's share or failed."""
        query = " ".join((query or "").split())
        if not self.enabled or len(query) < 4:
            return None
        if self.left_today() <= 0:
            await self.refresh_quota()  # a new paid plan is noticed without waiting for tomorrow
        if self.left_today() <= 0:
            self._count("skipped_allowance")
            return None
        return await self._search(query)

    async def refresh_quota(self) -> None:
        if self._refreshed and time.monotonic() - self._refreshed < REFRESH_SECONDS:
            return
        self._refreshed = time.monotonic()
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        try:
            resp = await self._client.get(USAGE_URL, headers={"X-API-Key": self.settings.compsapi_key})
        except httpx.HTTPError:
            return
        if resp.status_code == 200:
            self._record(resp, search=False)
            try:
                body = resp.json()  # the plan is in the reply, not only in the headers
                quota, used = int(body.get("monthly_quota") or 0), int(body.get("monthly_used") or 0)
            except (ValueError, TypeError, AttributeError):
                return
            if quota > 0:
                data, plan = self._load(), str(body.get("plan") or "").lower()
                data["paid"] = plan != "free" if plan else data["paid"]
                self._save({**data, "quota": quota, "used": used})

    # ---- one-off test ----------------------------------------------------------------------------------------
    def trial_report(self) -> dict[str, Any]:
        try:
            return json.loads(self.trial_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"state": "running" if self._task and not self._task.done() else "waiting for a key"}

    def start_trial(self) -> None:
        """Called at start-up and when the key is saved; a finished test is not repeated."""
        self._paused_until = 0.0
        if self.enabled and self.trial_report().get("round") != TRIAL_ROUND and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._trial(), name="compsapi-trial")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._client is not None:
            await self._client.aclose()

    async def _trial(self) -> None:
        await self.refresh_quota()
        if not self.paid_plan:  # 12 searches: too many for the free plan
            return
        from app.services.same_item import agreeing, is_same_item, search_words

        probes = []
        for title in PROBES:
            started = time.monotonic()
            sales = await self._search(search_words(title)) or []
            kept = agreeing(title, sales)
            probes.append({
                "title": title, "query": search_words(title), "seconds": round(time.monotonic() - started, 1),
                "returned": len(sales), "used": len(kept),
                "rows": [{"title": c.title[:120], "gbp": c.price_gbp, "same": is_same_item(title, c), "used": c in kept}
                         for c in sales]})
        self.trial_path.write_text(json.dumps({
            "state": "done", "round": TRIAL_ROUND, "finished_at": self._now().isoformat(), "probes": probes}), encoding="utf-8")

    def status(self) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False}
        data = self._load()
        return {"enabled": True, "month_used": data["used"], "month_quota": data["quota"],
                "left": max(0, data["quota"] - data["used"]), "renews": self.renews().isoformat(),
                "renews_text": f"{self.renews().day} {self.renews():%B}", "left_today": self.left_today(),
                "day_total": self.day_total(), "asked_first": self.paid_plan, "last_error": self.last_error or None,
                "test": self.trial_report().get("state"), **self.stats}

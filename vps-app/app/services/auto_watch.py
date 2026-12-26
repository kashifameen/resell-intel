"""Watchlist entries the app adds by itself, so the watchlist stays sharp with no upkeep.

* ``AutoWatch.consider``: every HIGH PRIORITY deal that sells fast (10+ sales in 30 days) goes on the admin's watchlist
  under its set number, model number or normalised name. It uses what was already found out: no extra search.
* ``WeeklySweep``: once a week, up to 18 products that can be bought now (older or limited LEGO, newly released sealed
  Pokémon, One Piece and Lorcana, limited editions, and the release radar's picks) are priced on eBay, one search each, a
  few an hour and only from spare searches. Those selling well above retail, steadily or fast, are added.

* ``AutoWatch.add_releases``: a sealed hobby box, jumbo box or the like that the release radar expects is watched before it
  comes out, at its UK retail price, until 30 days after release. ``add_preordered`` does the same for the boxes Topps UK has
  already sold as a pre-order: its own page gives the price and the release date.

* ``AutoWatch.add_retiring``: the LEGO sets LEGO itself says will retire soon, at 30% off their UK retail price
  (services/retiring_lego.py). Kept for four months after LEGO last named them.

The target price of the first two is what leaves the user's own minimum profit and ROI after fees, postage and packaging. An entry with no
fresh win for 30 days removes itself. One the user removes stays away until it would have expired anyway.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select

from app.models import Deal, Raffle, User, WatchItem
from app.services.alert_tier import HIGH, alert_tier
from app.services.card_box import is_release_box
from app.services.normalizer import normalize_ingest_payload
from app.services.postage import with_postage
from app.services.product_key import comparable, plain_title, product_key
from app.services.sales_speed import FAST_FROM, count_text, rating
from app.services.search_guard import OVER_CAP, RESERVED, WEEKLY_CHECK
from app.services.watchlist import term_matches

logger = logging.getLogger("resell-intel.auto-watch")

MAX_AUTO_PER_USER = 100
WELL_ABOVE_RETAIL = 1.25
TRY_AGAIN_DAYS = 28
AT_RRP = 1.05  # Topps UK often asks a little more on release day (2026 Topps Chrome Formula 1: £415 as a pre-order, then £435). Its
#                own release-day draw is priced as a deal in any case; the radar corrects the retail price when it has moved more
RELEASE_AHEAD_DAYS, RELEASE_KEPT_DAYS = 120, 30
RETIRING_KEPT_DAYS = 120  # after LEGO last named the set: other shops clear theirs later
MAX_RETIRING = 150  # beside MAX_AUTO_PER_USER, so that these never push out a winner
BY_HAND_OR_FORECAST = ("", "release", "retiring")  # entries whose target does not come from real sales
GROUPS = ("radar", "cards", "lego", "collectibles")
WANTS_AN_HOUR = 3
SILENT_HOURS = 3  # wait this long when the price service answers nothing at all
NO_SEARCH, NO_ANSWER = "no search to be had", "eBay prices could not be read"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _model_name(code: str) -> str:
    """"SN850X 4TB" from "sn850x 4tb", and "HD440" from "hd440 giftset": the edition behind a key is no name to show."""
    number, *more = code.split()
    return " ".join([number, *(word for word in more if word.endswith(("tb", "gb")))]).upper()


def buy_target(value: float, runtime, title: str, price: float | None = None, category: str = "") -> tuple[float, float]:
    """(target buy price, payout) for something that sells for ``value``: the payout is what is left after fees, postage and
    packaging, and the target leaves the user's minimum profit out of it, and their minimum ROI."""
    sized = with_postage(runtime, title, price, category)
    payout = value * (1 - sized.platform_fee_pct / 100) - sized.default_shipping_gbp
    return round(min(payout - sized.min_net_profit_gbp, payout / (1 + sized.min_roi_pct / 100)), 2), round(payout, 2)


def _loses_money(raffle: Raffle) -> bool:
    """A loss even at the radar's high estimate. One that only loses at the low estimate is still worth hearing about."""
    return raffle.recommendation == "skip" and (raffle.est_profit_high_gbp or 0) <= 0


class AutoWatch:
    def __init__(self, session_factory, settings, watchlist) -> None:
        self.session_factory, self.settings, self.watchlist = session_factory, settings, watchlist
        self.stats: Counter = Counter()

    # ---- adding ----------------------------------------------------------------------------------------------
    def consider(self, deal_id: str) -> int:
        """Put a fast HIGH PRIORITY winner on the watchlist, or refresh its entry. Returns how many were added. Never raises."""
        if not self.settings.auto_watch_enabled:
            return 0
        try:
            with self.session_factory() as db:
                deal = db.get(Deal, deal_id)
                if deal is None or (deal.sold_30d_count or 0) < FAST_FROM or deal.bundle_items or alert_tier(deal).name != HIGH:
                    return 0
                added = self._put(db, deal.title, deal.avg_sold_price_gbp, deal.sold_30d_count, source="auto", url=deal.buy_url or "",
                                  price=deal.buy_price_gbp, shop=deal.retailer or "", category=deal.category or "", owner=deal.owner_user_id)
                db.commit()
        except Exception as exc:
            logger.warning("Could not add a winner to the watchlist: %s", exc)
            return 0
        self.watchlist.invalidate()
        return added

    def add_target(self, title: str, value: float, sold_30d: int, *, url: str, price: float, shop: str) -> int:
        """A weekly find. Same entry as a winner's, tagged as coming from the weekly check."""
        with self.session_factory() as db:
            added = self._put(db, title, value, sold_30d, source="radar", url=url, price=price, shop=shop)
            db.commit()
        self.watchlist.invalidate()
        return added

    def add_releases(self, raffles: list[Raffle], today: date | None = None) -> int:
        """Watch the radar's upcoming hobby boxes at their UK retail price. Returns how many were added. Never raises."""
        if not self.settings.auto_watch_enabled:
            return 0
        today, added = today or _now().date(), 0
        try:
            with self.session_factory() as db:
                admins = db.execute(select(User).where(User.is_admin.is_(True))).scalars().all()
                for r in raffles:
                    if r.source != "radar" or not is_release_box(r.title):
                        continue
                    if _loses_money(r):  # Topps' own list may have put it there before the radar knew
                        self._drop_release(db, r.title)
                        continue
                    try:
                        out_on = date.fromisoformat((r.release_date or "")[:10])
                    except ValueError:
                        continue
                    if not r.retail_price_gbp:
                        self.stats["release_without_rrp"] += 1
                        continue
                    if not today - timedelta(days=RELEASE_KEPT_DAYS) < out_on <= today + timedelta(days=RELEASE_AHEAD_DAYS):
                        continue
                    added += sum(self._put_release(db, user, r.title, r.retail_price_gbp, out_on) for user in admins)
                db.commit()
        except Exception as exc:
            logger.warning("Could not put the coming releases on the watchlist: %s", exc)
            return 0
        self.stats["releases_added"] += added
        self.watchlist.invalidate()
        return added

    def add_preordered(self, boxes: list[dict[str, Any]]) -> int:
        """Watch the boxes Topps UK has sold as a pre-order. The radar knows more (a date that moved, or that a box would lose
        money), so this only fills in what is missing. Returns how many were added. Never raises."""
        if not self.settings.auto_watch_enabled:
            return 0
        added = 0
        try:
            with self.session_factory() as db:
                admins = db.execute(select(User).where(User.is_admin.is_(True))).scalars().all()
                losing = {product_key(plain_title(r.title)) for r in db.execute(
                    select(Raffle).where(Raffle.source == "radar", Raffle.recommendation == "skip",
                                         Raffle.release_date >= _now().date().isoformat())).scalars() if _loses_money(r)}
                for box in boxes:
                    if product_key(plain_title(box["title"])) not in losing:
                        added += sum(self._put_release(db, user, box["title"], box["price"], box["out"], only_new=True) for user in admins)
                db.commit()
        except Exception as exc:
            logger.warning("Could not put the pre-ordered boxes on the watchlist: %s", exc)
            return 0
        self.stats["preordered_added"] += added
        if added:
            self.watchlist.invalidate()
        return added

    def add_retiring(self, sets: list[dict[str, Any]]) -> int:
        """Watch LEGO sets that retire soon at a price worth holding them for: [{number, title, rrp}]. Returns how many were
        added. Never raises. An entry priced from real sales, or one of the user's own for the same set, stays as it is."""
        if not self.settings.auto_watch_enabled or not sets:
            return 0
        now, added = _now(), 0
        until = now + timedelta(days=RETIRING_KEPT_DAYS)
        try:
            with self.session_factory() as db:
                for user in db.execute(select(User).where(User.is_admin.is_(True))).scalars().all():
                    mine = db.execute(select(WatchItem).where(WatchItem.user_id == user.id)).scalars().all()
                    by_key = {w.product_key: w for w in mine if w.source and w.product_key}
                    by_hand = [w for w in mine if not w.source and (w.target_price_gbp is not None or w.product_key or w.kind != "keyword")]  # not just "lego"
                    count = sum(1 for w in mine if w.source == "retiring" and not w.dismissed)
                    for s in sorted(sets, key=lambda s: -s["rrp"]):
                        product, target = f"lego:{s['number']}", round(s["rrp"] * (1 - self.settings.retiring_lego_off_pct / 100), 2)
                        row = by_key.get(product)
                        if row is not None and row.source != "retiring" and not row.dismissed:
                            continue
                        if row is not None and row.dismissed:
                            row.expires_at = max(until, row.expires_at.replace(tzinfo=timezone.utc) if row.expires_at else until)
                            continue  # the user took it off: not again while LEGO still lists it
                        if any(self._covers(w, product, s["title"], s.get("url", ""), target) for w in by_hand):
                            continue
                        if row is None:
                            if count >= MAX_RETIRING:
                                continue  # no more new ones, but those that are watched stay up to date
                            row = by_key[product] = WatchItem(user_id=user.id, kind="sku", term=f"LEGO {s['number']}", product_key=product, source="retiring")
                            db.add(row)
                            count, added = count + 1, added + 1
                        row.note, row.rrp_gbp, row.target_price_gbp = s["title"][:200], s["rrp"], target
                        row.last_win_at, row.expires_at = now, until
                db.commit()
        except Exception as exc:
            logger.warning("Could not put the retiring LEGO sets on the watchlist: %s", exc)
            return 0
        self.stats["retiring_added"] += added
        self.watchlist.invalidate()
        return added

    def _drop_release(self, db, name: str) -> None:
        for row in db.execute(select(WatchItem).where(WatchItem.source == "release", WatchItem.dismissed.is_(False),
                                                      WatchItem.product_key == (product_key(plain_title(name)) or "?"))).scalars():
            db.delete(row)
            self.stats["release_would_lose_money"] += 1

    def _put_release(self, db, user: User, name: str, rrp: float, out_on: date, *, only_new: bool = False) -> int:
        title = plain_title(name)
        product, target = product_key(title), round(rrp * AT_RRP, 2)
        if not product:
            self.stats["no_clear_product"] += 1
            return 0
        mine = db.execute(select(WatchItem).where(WatchItem.user_id == user.id)).scalars().all()
        row = next((w for w in mine if w.source and w.product_key == product), None)
        if (row is not None and (row.dismissed or row.source != "release")) or any(
                self._covers(w, product, title, "", target) for w in mine if not w.source):
            return 0  # removed by the user, already priced from real sales, or their own entry has it
        new = row is None
        if only_new and not new:
            return 0
        if new:
            self._make_room(db, [w for w in mine if w.source not in ("", "retiring") and not w.dismissed])
            row = WatchItem(user_id=user.id, kind="product", term=title[:300], product_key=product, source="release")
            db.add(row)
        row.note, row.target_price_gbp = title[:200], target
        row.last_win_at = datetime(out_on.year, out_on.month, out_on.day, tzinfo=timezone.utc)
        row.expires_at = row.last_win_at + timedelta(days=RELEASE_KEPT_DAYS + 1)
        db.flush()
        return int(new)

    def _put(self, db, title: str, value: float, sold_30d: int, *, source: str, url: str, price: float, shop: str,
             category: str = "", owner: int | None = None) -> int:
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        product, title = product_key(title, url), plain_title(title)
        if not product:
            self.stats["no_clear_product"] += 1  # a name that could be several things would alert on all of them
            return 0
        kind, _, code = product.partition(":")
        now, added = _now(), 0
        for user in db.execute(select(User).where(User.is_admin.is_(True))).scalars().all():
            if owner is not None and owner != user.id:
                continue
            runtime = snapshot_settings(get_or_create_runtime_settings(db, self.settings, user.id))
            target, payout = buy_target(value, runtime, title, price, category)
            if target <= 0:
                self.stats["no_room_for_profit"] += 1
                continue
            mine = db.execute(select(WatchItem).where(WatchItem.user_id == user.id)).scalars().all()
            row = next((w for w in mine if w.source and w.product_key == product), None)
            if any(self._covers(w, product, title, url, target) for w in mine if not w.source):
                self.stats["already_watched_by_hand"] += 1
                if row is not None and not row.dismissed:  # added by hand after the app had: one is enough. A removed one is remembered
                    db.delete(row)
                continue
            if row is not None and row.dismissed:
                self.stats["removed_by_you_before"] += 1
                continue
            if row is None:
                self._make_room(db, [w for w in mine if w.source not in ("", "retiring") and not w.dismissed])
                row = WatchItem(user_id=user.id, kind="sku" if kind in ("lego", "model") else "product",
                                term=(f"LEGO {code}" if kind == "lego" else _model_name(code) if kind == "model" else title)[:300],
                                product_key=product, source=source)
                db.add(row)
                added += 1
            elif source == "auto" or row.source in ("release", "retiring"):
                if row.source == "retiring" and not row.hits:
                    row.last_hit_at = None  # an offer that was too dear to hold: nobody was told of it, so it keeps nothing quiet
                row.source = source  # a weekly find, a new release or a retiring set that has since sold for real
            row.note, row.value_gbp, row.payout_gbp, row.target_price_gbp, row.sold_30d = title[:200], value, payout, target, sold_30d
            row.last_win_at, row.expires_at = now, now + timedelta(days=self.settings.auto_watch_days)
            if source == "auto" or not row.last_hit_at:  # so the deal it came from does not set it off again straight away
                row.last_hit_at, row.last_hit_url, row.last_hit_price_gbp = now, url, price
                row.last_hit_title, row.last_hit_shop = title, shop[:160]
        self.stats["added" if added else "refreshed"] += 1
        return added

    @staticmethod
    def _covers(entry: WatchItem, product: str, title: str, url: str, target: float) -> bool:
        """The user's own entry already watches this product. A link watches one page only, a keyword that is switched off
        nothing, and a broad keyword with a lower target of its own not at this price. One for exactly this product that they
        switched off still counts: they want no alerts for it."""
        if entry.kind == "url" or (entry.kind == "keyword" and not entry.product_key and not entry.active):
            return False
        if entry.product_key:
            return entry.product_key == product and comparable(title, entry.note)
        if not term_matches(entry.kind, entry.term, title, title, [url]):
            return False
        return entry.kind != "keyword" or entry.target_price_gbp is None or entry.target_price_gbp >= target * 0.9

    def watches(self, title: str, url: str) -> bool:
        """The app has an entry of its own for this product."""
        product = product_key(title, url)
        with self.session_factory() as db:
            return bool(product) and db.execute(select(WatchItem.id).where(
                WatchItem.product_key == product, WatchItem.source.not_in(BY_HAND_OR_FORECAST), WatchItem.dismissed.is_(False)).limit(1)).first() is not None

    @staticmethod
    def _make_room(db, entries: list[WatchItem]) -> None:
        oldest = sorted(entries, key=lambda w: w.last_win_at.replace(tzinfo=timezone.utc) if w.last_win_at else _now())
        for row in oldest[:max(0, len(entries) - MAX_AUTO_PER_USER + 1)]:
            db.delete(row)

    # ---- expiring --------------------------------------------------------------------------------------------
    def expire(self, now: datetime | None = None) -> int:
        with self.session_factory() as db:
            gone = db.execute(delete(WatchItem).where(WatchItem.source != "", WatchItem.expires_at < (now or _now()))).rowcount
            db.commit()
        if gone:
            self.stats["expired"] += gone
            self.watchlist.invalidate()
        return gone


class WeeklySweep:
    def __init__(self, settings, session_factory, auto_watch: AutoWatch, guard, worker_pool, shop_targets,
                 known_which=lambda texts, radar=True: [False] * len(texts), now=_now) -> None:
        self.settings, self.session_factory, self.auto_watch = settings, session_factory, auto_watch
        self.guard, self.worker_pool, self.shop_targets = guard, worker_pool, shop_targets
        self._wanted = 0  # products still to check, as far as the last look could tell
        self.known_which, self._now = known_which, now  # (texts, radar=) -> [bool]: priced lately, so no news
        self.path = Path(settings.version_file_path).with_name("weekly_sweep.json")
        try:
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            self.state["week"], self.state["checked"], self.state["tried"]
        except (OSError, ValueError, KeyError, TypeError):
            self.state = {"week": "", "checked": [], "tried": {}}
        for checked in self.state["checked"]:  # written by a version that did not note the names
            self.state["tried"].setdefault(self._by_name(checked["title"]), self._now().date().isoformat())

    @staticmethod
    def _by_name(title: str) -> str:
        """A product that was tried is known by its name too: an update may give it another key (services/product_key.py)."""
        return f"title:{title[:120].lower()}"

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.state), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not save the weekly check: %s", exc)

    def _roll(self) -> None:
        week = self._now().strftime("%G-W%V")
        if self.state["week"] != week:
            cutoff = (self._now() - timedelta(days=TRY_AGAIN_DAYS)).date().isoformat()
            self.state = {"week": week, "checked": [], "tried": {k: d for k, d in self.state["tried"].items() if d > cutoff}, "failed": {}}

    # ---- what to check ---------------------------------------------------------------------------------------
    def _radar_targets(self) -> dict[str, dict[str, Any]]:
        today, out = self._now().date(), {}
        with self.session_factory() as db:
            rows = db.execute(select(Raffle).where(Raffle.source == "radar", Raffle.status == "open", Raffle.recommendation != "skip",
                                                   Raffle.retail_price_gbp >= self.settings.apify_min_buy_gbp)).scalars().all()
        for r in rows:
            try:
                out_on = date.fromisoformat((r.release_date or "")[:10])
            except ValueError:
                continue
            url = r.entry_url or next((s.get("url", "") for s in r.sources), "")
            key = product_key(r.title, url)
            if key and url.startswith("http") and today - timedelta(days=120) <= out_on <= today + timedelta(days=14):
                out[key] = {"group": "radar", "title": r.title, "url": url, "price": r.retail_price_gbp, "was": None, "image": "",
                            "shop": r.retailer or "Release radar", "in_stock": False}
        return out

    def targets(self) -> list[tuple[str, dict[str, Any]]]:
        """Products to check, best first, taking turns between the groups so no one group uses up the week. Run in a thread:
        there can be hundreds to compare with the recent deals."""
        found = {**self.shop_targets(), **self._radar_targets()}
        with self.session_factory() as db:
            watched = set(db.execute(select(WatchItem.product_key).where(WatchItem.product_key != "", WatchItem.source.not_in(("release", "retiring")))).scalars().all())
        by_group: dict[str, list[tuple[str, dict[str, Any]]]] = {g: [] for g in GROUPS}
        for radar in (True, False):  # the radar knows its own products: for those, only the recent deals count
            fresh = [(key, t) for key, t in found.items() if (t["group"] == "radar") == radar and key not in watched
                     and not {key, self._by_name(t["title"])} & self.state["tried"].keys()]
            for (key, t), known in zip(fresh, self.known_which([f"Title: {t['title']}\nURL: {t['url']}" for _, t in fresh], radar=not radar)):
                if not known:
                    by_group[t["group"]].append((key, t))
        for rows in by_group.values():  # the biggest real discounts first, then the dearer (more room for profit)
            rows.sort(key=lambda kt: (kt[1]["price"] / kt[1]["was"] if kt[1]["was"] and kt[1]["was"] > kt[1]["price"] else 1.0, -kt[1]["price"]))
        out = []
        while any(by_group.values()):
            out += [by_group[g].pop(0) for g in GROUPS if by_group[g]]
        return out

    # ---- checking --------------------------------------------------------------------------------------------
    async def tick(self) -> int:
        """Check as many as may be searched for right now. Returns how many were checked."""
        if not (self.settings.weekly_sweep_enabled and self.settings.auto_watch_enabled):
            return 0
        self._roll()
        done = 0
        if self.state.get("silent_until", "") > self._now().isoformat():
            return 0  # eBay prices could not be read at all a moment ago
        left = self.settings.weekly_sweep_targets - len(self.state["checked"])
        self._wanted = max(0, left)
        if left <= 0 or self.guard.room(WEEKLY_CHECK) <= 0:
            return 0
        silent: list[tuple[str, dict[str, Any]]] = []  # got no answer this time
        answered = False
        found = [(key, t) for key, t in await asyncio.to_thread(self.targets) if not self.guard.has_to_wait(WEEKLY_CHECK, t["title"], t["url"])][:left]
        self._wanted = len(found)
        for key, target in found:
            if self.guard.room(WEEKLY_CHECK) <= 0:
                break
            result = await self._check(target)
            if result == NO_SEARCH:
                continue  # its lane is full: the next product may still have room, and this one is in line again next time
            if result == NO_ANSWER:
                silent.append((key, target))
                if len(silent) >= 2 and not answered:
                    break  # it is not the product, it is the price service
                continue
            answered = True
            self._note(key, target, result)
            done += 1
        failed = self.state.setdefault("failed", {})
        for key, target in silent:  # two goes once others did get an answer, eight while nothing does
            failed[key] = failed.get(key, 0) + (4 if answered or failed.get(key, 0) >= 4 else 1)
            if failed[key] >= 8:
                self._note(key, target, NO_ANSWER)
                done += 1
        if silent:
            self.state["silent_until"] = "" if answered else (self._now() + timedelta(hours=SILENT_HOURS)).isoformat()
            self._save()
        return done

    def wants(self) -> int:
        """Searches the shops should leave free this hour, so that a busy day at the shops does not starve the weekly check."""
        return min(WANTS_AN_HOUR, self._wanted) if self.settings.weekly_sweep_enabled and self.settings.auto_watch_enabled else 0

    def _note(self, key: str, target: dict[str, Any], result: str) -> None:
        self.state["tried"][key] = self.state["tried"][self._by_name(target["title"])] = self._now().date().isoformat()
        self.state["checked"].append({"title": target["title"][:120], "retail": target["price"], "result": result})
        self._save()

    async def _check(self, target: dict[str, Any]) -> str:
        """What came of pricing one product."""
        from app.services.shop_watch import shop_payload
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        payload = shop_payload(target["shop"], "weekly", title=target["title"], url=target["url"], price=target["price"],
                               was=target["was"], image=target["image"], note="Weekly check of current releases")
        lead, why = normalize_ingest_payload(payload.model_copy(update={"channel_name": WEEKLY_CHECK}))
        if lead is None:
            return f"left out: {why}"
        lead.retried = True  # a failed lookup is simply tried again with the next round
        try:
            if target.get("in_stock", True):  # on sale now: priced like any post, so a real deal also reaches the feed
                deal = await self.worker_pool.process_lead(lead)
                value, sold = (deal.avg_sold_price_gbp, deal.sold_30d_count) if deal is not None else (None, None)
            else:
                with self.session_factory() as db:
                    runtime = snapshot_settings(get_or_create_runtime_settings(db, self.settings))
                found = await self.worker_pool.fast_price.price(lead, runtime)
                value, sold = (found.research.avg_sold_price_gbp, found.research.sold_30d_count) if found is not None else (None, None)
        except Exception as exc:
            logger.warning("Weekly check of one product failed: %s", exc)
            return "check failed"
        if value is None:
            if lead.not_priced in (OVER_CAP, RESERVED):
                return NO_SEARCH
            return NO_ANSWER if lead.lookup_failed else "no profit in it" if lead.no_profit else "no usable eBay sales"
        text = f"sells for £{value:.2f}" + (f", {count_text(sold)}" if sold is not None else "")
        if rating(sold) not in ("fast", "steady"):
            return f"{text}: too slow"
        if value < target["price"] * WELL_ABOVE_RETAIL or not self._pays(value, target):
            return f"{text}: not enough above retail"
        added = self.auto_watch.add_target(target["title"], value, sold, url=target["url"], price=target["price"], shop=target["shop"])
        # a High Priority one has been added as a winner by now
        return f"{text}: {'added to the watchlist' if added or self.auto_watch.watches(target['title'], target['url']) else 'you watch it already'}"

    def _pays(self, value: float, target: dict[str, Any]) -> bool:
        """At today's retail price it already leaves the user's minimum profit."""
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        with self.session_factory() as db:
            runtime = snapshot_settings(get_or_create_runtime_settings(db, self.settings))
        return target["price"] <= buy_target(value, runtime, target["title"], target["price"])[0] + 0.005

    def status(self) -> dict[str, Any]:
        self._roll()
        checked = self.state["checked"]
        return {"week": self.state["week"], "checked": len(checked), "of": self.settings.weekly_sweep_targets,
                "added": sum(1 for c in checked if c["result"].endswith("added to the watchlist")), "latest": checked[-6:]}

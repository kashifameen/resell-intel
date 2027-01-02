"""Ingestion endpoint (POST /api/ingest) with X-API-Key auth, filtering, and 24h dedup."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import zlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Header, HTTPException, Request, status
from sqlalchemy import select

from app.models import Raffle
from app.schemas import ChannelCatalogue, ForwarderHeartbeat, IngestPayload, SecondCatalogue
from app.services.demand import is_order_log
from app.services.shop_list import SHOP_GUILD, known_shop, shop_bucket
from app.services.normalizer import (
    ORDINARY_SHOES,
    claim_lead_if_new,
    dedup_with_price,
    forget_seen_lead,
    flatten_payload,
    is_clothing_post,
    is_duplicate_within_24h,
    is_ignored_channel,
    leave_for_others,
    normalize_ingest_payload,
    why_excluded,
    worn_edge,
)
from app.services.raffles import _shop_page, draw_is_over, invitation_told, invite_lead, is_invite_text, raffle_lead
from app.services.worker import get_or_create_runtime_settings

logger = logging.getLogger("resell-intel.ingest")

from app.services.alert_speed import parse_posted
from app.services.card_box import is_release_box
from app.services.claude_backlog import lead_priority
from app.services.fast_price import read_plain_post
from app.services.flip_notes import is_flips_channel
from app.services.lanes import is_worn, why_not_worth
from app.services.lego import post_is_accessory
from app.services.monitor_embed import read_monitor_post
from app.services import drop_items, topps_calendar
from app.services.drop_calendar import TOPPS
from app.services.drop_day import still_to_come
from app.services.new_release import is_announced_edition
from app.services.prefilter import is_bulky, is_gwp_or_live_rip, is_hyped_offer, no_margin_at_rrp, old_price
from app.services.product_memory import post_title
from app.services.second_server import MAIN, SECOND, without_its_name
from app.services.said_elsewhere import full_title
from app.services.stock_words import comes_back, is_sold_out, none_left, says_on_sale

router = APIRouter(prefix="/api", tags=["ingest"])


def _require_api_key(request: Request, x_api_key: str | None) -> None:
    settings = request.app.state.settings
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), settings.ingest_secret.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key header.",
        )


@router.post("/forwarder/heartbeat", status_code=status.HTTP_202_ACCEPTED)
async def forwarder_heartbeat(
    payload: ForwarderHeartbeat,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    """The LXC forwarder reports in every 60s; silence for 15 min alerts the admin."""
    _require_api_key(request, x_api_key)
    monitor = request.app.state.forwarder_monitor
    monitor.record_heartbeat(payload.model_dump())
    broker = request.app.state.remote_fetch
    broker.paused_until = time.monotonic() + max(0, min(payload.ebay_paused_seconds, 3600))
    await monitor.check()  # sends the "back online" alert straight away
    compare = request.app.state.server_compare
    return {"status": "ok", "second_server": compare.wanted if compare.on else ""}


@router.post("/forwarder/second", status_code=status.HTTP_202_ACCEPTED)
async def second_server_post(payload: IngestPayload, request: Request, x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> dict:
    """A post of the second Discord server. Always counted for background comparison, and forwarded into the deal pipeline
    when ``second_server_live`` is enabled (or while the main server is silent and ``second_server_stands_in`` is on).
    Its server's name is stripped before anything is stored or shown."""
    _require_api_key(request, x_api_key)
    state = request.app.state
    if not state.server_compare.hear(SECOND, payload):
        return {"status": "off"}
    live = bool(getattr(state.settings, "second_server_live", False))
    stand_in = bool(state.settings.second_server_stands_in and state.forwarder_monitor.main_is_gone())
    if not (live or stand_in):
        return {"status": "counted"}
    if stand_in:
        state.worker_pool.stats["second_server_stood_in"] += 1
    if live:
        state.worker_pool.stats["second_server_forwarded"] += 1
    state.worker_pool.speed.record_received(payload.timestamp)
    return await handle_payload(request.app, without_its_name(payload, state.server_compare.wanted))


@router.post("/forwarder/second/channels", status_code=status.HTTP_202_ACCEPTED)
async def second_server_channels(catalogue: SecondCatalogue, request: Request, x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> dict:
    _require_api_key(request, x_api_key)
    stored = await asyncio.to_thread(request.app.state.server_compare.store_channels, [c.model_dump() for c in catalogue.channels], catalogue.guild)
    return {"status": "ok", "stored": stored}


MAX_RESULT_BYTES = 4 * 1024 * 1024


@router.post("/forwarder/channels", status_code=status.HTTP_202_ACCEPTED)
async def forwarder_channels(
    catalogue: ChannelCatalogue,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    """The forwarder's full channel list, so the VPS can pick which channels are worth analysing."""
    _require_api_key(request, x_api_key)
    picker = request.app.state.channel_picker
    stored = picker.store_catalogue(catalogue.guild, [c.model_dump() for c in catalogue.channels])
    return {"status": "ok", "stored": stored, **{k: v for k, v in picker.summary().items() if k != "enabled"}}


@router.get("/forwarder/jobs")
async def forwarder_jobs(
    request: Request,
    wait: float = 25.0,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    """Long-poll: the LXC asks for eBay pages to fetch from the home connection."""
    _require_api_key(request, x_api_key)
    jobs = await request.app.state.remote_fetch.next_jobs(max_jobs=3, wait=min(max(wait, 0.0), 30.0))
    return {"jobs": jobs}


def _decode_result_body(raw: bytes, encoding: str) -> dict:
    if "gzip" in (encoding or "").lower():
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decomp.decompress(raw, MAX_RESULT_BYTES + 1)
        if len(raw) > MAX_RESULT_BYTES or decomp.unconsumed_tail:
            raise HTTPException(status_code=413, detail="Result too large.")
    elif len(raw) > MAX_RESULT_BYTES:
        raise HTTPException(status_code=413, detail="Result too large.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Body must be JSON.") from None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object.")
    return data


@router.post("/forwarder/jobs/{job_id}/result", status_code=status.HTTP_202_ACCEPTED)
async def forwarder_job_result(
    job_id: str,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    _require_api_key(request, x_api_key)
    data = _decode_result_body(await request.body(), request.headers.get("content-encoding", ""))
    try:
        code = int(data.get("status") or 0)
    except (TypeError, ValueError):
        code = 0
    accepted = request.app.state.remote_fetch.complete(
        job_id[:32], status=code, final_url=str(data.get("final_url") or "")[:2000], html=str(data.get("html") or "")
    )
    return {"status": "ok" if accepted else "expired"}


@router.post("/ingest", status_code=status.HTTP_202_ACCEPTED)
async def ingest_discord_message(
    payload: IngestPayload,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    _require_api_key(request, x_api_key)
    request.app.state.forwarder_monitor.record_ingest()
    request.app.state.worker_pool.speed.record_received(payload.timestamp)
    if not request.app.state.settings.discord_posts_enabled:  # switched off on the Settings page
        request.app.state.worker_pool.stats["ingest_discord_switched_off"] += 1
        return {"status": "ignored", "reason": "switched_off"}
    request.app.state.server_compare.hear(MAIN, payload)  # kept for the count, which a thread does. Nothing while no second server is named
    return await handle_payload(request.app, payload)


def split_products(payload: IngestPayload) -> list[IngestPayload]:
    """One payload per product when a post carries several product embeds (each with its own title and link)."""
    products = [e for e in payload.embeds if e.title and e.url]
    if len(products) != len(payload.embeds) or len({e.url for e in products}) < 2 or len({e.title for e in products}) < 2:
        return [payload]
    return [payload.model_copy(update={"embeds": [e], "attachments": []}) for e in products]


def _announced(key: str, at: str = "") -> str:
    """``at``: the day and hour it was announced for. The same page with another one was moved, and that is no repeat."""
    return hashlib.sha256(f"announced|{at}|{key}".encode() if at else f"announced|{key}".encode()).hexdigest()


def _price_in_hash(payload: IngestPayload, lead, post) -> None:
    """A shop's page seen again today is news when its price is a different one."""
    if post is not None and post.price and not payload.channel_name.endswith("-new"):
        dedup_with_price(lead, post.price)


def forget_shop_post(session_factory, payload: IngestPayload) -> None:
    """This listing was handed on but never got its search: when it comes again it is not a repeat."""
    lead, _ = normalize_ingest_payload(payload)
    if lead is not None:
        _price_in_hash(payload, lead, read_monitor_post(lead.unified_text, list(lead.urls or [])))
        with session_factory() as db:
            forget_seen_lead(db, lead)


def _flips_say(app, payload: IngestPayload) -> None:
    """Keeps what a flips channel writes about a product, for its listing (services/flip_notes.py). The post goes on as before."""
    notes = getattr(app.state, "flip_notes", None)
    if notes is None or not is_flips_channel(payload.channel_name):
        return
    try:
        if app.state.channel_picker.decide(payload.channel_id, payload.channel_name, payload.category_name)[1].startswith("skip"):
            return
        embeds = ("\n".join([e.title or "", e.description or "", *(f"{f.name}: {f.value}" for f in e.fields)]) for e in payload.embeds if e.description or e.fields)
        for typed in (*embeds, payload.content):  # the write-up may stand in an embed, below a ping or a remark
            notes.take(payload.channel_name, typed, flatten_payload(payload)[0], parse_posted(payload.timestamp))
    except Exception as exc:  # what a listing says besides must never stop a post being analysed
        logger.warning("Could not keep what a flips channel says: %s", exc)


async def _check_restock_waves(app, payload: IngestPayload) -> bool:
    """Alert immediately when an incoming Discord post matches a user's active 72h RestockPin (zero CompsAPI spend).

    Returns True when at least one wave alert was dispatched so ``handle_payload`` skips spending a new CompsAPI search.
    """
    try:
        from sqlalchemy import select as sqla_select
        from sqlalchemy.orm import selectinload
        from app.models import Deal, User
        from app.services.notifier import send_deal_notifications
        from app.services.restock_pins import match_restock_wave
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        text, urls = flatten_payload(payload)
        if not text or nothing_left(text) or is_second_hand(text, urls):
            return False
        post = read_monitor_post(text, urls)
        title = post.title if post and post.title else (payload.embeds[0].title if payload.embeds and payload.embeds[0].title else "")
        url = post.product_url if post and post.product_url else (urls[0] if urls else "")
        price = post.price if post else None
        if not (title or url):
            return False
        hits = match_restock_wave(app.state.session_factory, title=title, url=url, price_gbp=price)
        if not hits:
            return False
        alerted = False
        for hit in hits:
            with app.state.session_factory() as db:
                deal = db.execute(
                    sqla_select(Deal).options(selectinload(Deal.comps)).where(Deal.id == hit["deal_id"])
                ).scalar_one_or_none()
                user = db.get(User, hit["user_id"])
                if deal is None or user is None:
                    continue
                rt = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings, user.id))
                db.expunge(deal)
                db.expunge(user)
            deal.buy_price_gbp = hit["buy_price_gbp"]
            deal.buy_url = hit["buy_url"]
            deal.net_profit_gbp = hit["net_profit_gbp"]
            deal.net_roi_pct = hit["net_roi_pct"]
            deal.best_exit_net_gbp = hit["net_profit_gbp"]
            deal.best_exit_roi_pct = hit["net_roi_pct"]
            deal.link_status = "live"
            deal.stock_urgency = "Restock"
            await send_deal_notifications(
                deal,
                app.state.settings,
                session_factory=app.state.session_factory,
                alert_reason=f"Restock Wave #{hit['wave_number']}",
                user=user,
                user_settings=rt,
            )
            alerted = True
        return alerted
    except Exception:
        logger.debug("Restock wave check failed", exc_info=True)
        return False


async def handle_payload(app, payload: IngestPayload) -> dict:
    _flips_say(app, payload)
    if (af := getattr(app.state, "active_flips", None)) is not None:
        _t, _u = flatten_payload(payload)
        af.hear(payload.channel_name, _t, _u)
    from app.services.argos_stock import split_argos_stock_payload

    argos_parts = split_argos_stock_payload(payload, app.state.session_factory, getattr(app.state, "price_history", None))
    parts = argos_parts if argos_parts else split_products(payload)
    results = []
    for part in parts:
        if await _check_restock_waves(app, part):
            results.append({"status": "restock_wave_alerted"})
        else:
            results.append(await _handle_one(app, part))
    result = next((r for r in results if r.get("status") != "ignored"), results[0])
    _count_orders(app, payload, result)
    return result


def _count_orders(app, payload: IngestPayload, result: dict) -> None:
    """A post of a checkout log counts, unless the owner switched that channel off by hand."""
    if (demand := getattr(app.state, "demand", None)) is None:
        return
    if is_order_log(payload.channel_name) and result.get("reason") != "ignored_channel" \
            and app.state.channel_picker.decide(payload.channel_id, payload.channel_name, payload.category_name)[1] != "skipped by admin":
        demand.observe(payload)


async def _handle_one(app, payload: IngestPayload) -> dict:
    """Run one post through the filters and into the queue. Used by the Discord forwarder route and by the free
    deal-feed reader (services/deal_feeds.py). Records why a post was left out, per channel."""
    result = await _handle_payload(app, payload)
    sneaker_log = getattr(app.state, "sneaker_log", None)
    if sneaker_log is not None:
        sneaker_log.observe(payload)  # look-only count
    if result.get("status") == "ignored" and result.get("reason"):
        app.state.worker_pool.channels.record(payload.channel_id, payload.channel_name, f"skip:{result['reason']}")
        title = next((e.title for e in payload.embeds if e.title), "") or (payload.content or "")
        why = why_excluded(*flatten_payload(payload), payload.channel_name) if result["reason"] in ("excluded_category", ORDINARY_SHOES) else \
            f'it says "{nothing_left(flatten_payload(payload)[0])}"' if result["reason"] == "sold_out" else result.get("why", "")
        app.state.worker_pool.channels.note_left_out(payload.channel_id, payload.channel_name, result["reason"], title, why)
        app.state.worker_pool.blocked.add(payload.channel_name, result["reason"], title, flatten_payload(payload)[0], why)
    return result


def nothing_left(text: str) -> str:
    """The words by which a post says that nobody can buy it now, or "". An invitation can be asked for all the same."""
    return "OOS" if is_sold_out(text) else "" if is_invite_text(text) and not draw_is_over(text) else none_left(text)


def _title_of(text: str, urls: list[str]) -> str:
    """What the post calls the goods, whether a monitor wrote it or a person."""
    post = read_monitor_post(text, urls)
    if post is None or not post.title:
        post = read_plain_post(text, urls)
    return post.title if post is not None else ""


def _check_watchlist(app, payload: IngestPayload, *, draw: bool = False, announced: str = "") -> None:
    """Alert users whose watchlist this post matches. No AI, no lookups; brand-new retail posts only. ``draw``: a raffle or an invitation,
    which can be entered whatever its stock. ``announced``: when it comes, for what nobody can buy yet."""
    watch = getattr(app.state, "watchlist", None)
    if watch is None or not getattr(app.state.settings, "watchlist_enabled", True):
        return
    try:
        lead, reason = normalize_ingest_payload(payload)
        if lead is not None:
            text, urls = lead.unified_text, list(lead.urls or [])
        elif reason in ("no_price", ORDINARY_SHOES):
            text, urls = flatten_payload(payload)
        else:
            return  # second-hand, single cards, tickets, chatter
        gone = is_sold_out(text) if draw else bool(nothing_left(text))
        title = _title_of(text, urls)
        coming = still_to_come(title, text, known=_announced_for(app, urls)) if not draw and is_worn(title) else None  # shoes and clothes: "Dropping Friday 11am"
        later = coming.words if coming is not None else comes_back(text) if gone and not draw else ""  # worth knowing for who waits for it, as long as it does not read as "buy it now"
        later = later or announced
        if gone and not later:
            return  # nothing to buy yet, and a hit now would hide the one that says it is in stock
        for hit in watch.check(text, urls, payload.channel_name, later=later, shoes=reason == ORDINARY_SHOES):
            app.state.worker_pool.stats["watchlist_hit"] += 1
            asyncio.get_running_loop().create_task(watch.send(hit))
    except Exception as exc:  # a watchlist problem must never stop a post being analysed
        logger.debug("Watchlist check failed: %s", exc)


def _topps_dates(app, payload: IngestPayload) -> str:
    """Keeps the day and hour a Topps UK release or staff-written UK drop/draw is announced for (services/topps_calendar.py)."""
    calendar = getattr(app.state, "drop_calendar", None)
    if calendar is None or not calendar.is_on(TOPPS):
        return ""
    try:
        text, urls = flatten_payload(payload)
        _, why = app.state.channel_picker.decide(payload.channel_id, payload.channel_name, payload.category_name)
        if why.startswith("skip"):
            return ""
        posted = parse_posted(payload.timestamp, calendar.now())
        if topps_calendar.HOST in text:
            is_calendar, kept, told = topps_calendar.take(calendar, payload.content or "", text, urls, posted)
            if is_calendar and not told:  # no reminder follows, and somebody may wait for just this
                _check_watchlist(app, payload, announced=kept.replace("listed: ", "") if kept.startswith("listed") else "")
            return kept if is_calendar else ""
        elif topps_calendar.is_staff_drop_channel(payload.channel_name):
            from app.services.worker import get_or_create_runtime_settings, snapshot_settings

            with app.state.session_factory() as db:
                rt = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))
            kept_n, _ = topps_calendar.take_staff(calendar, payload.content or "", text, urls, posted, runtime_settings=rt)
            if kept_n:
                return f"staff drop reminders ({kept_n})"
        return ""
    except Exception as exc:  # a reminder that cannot be kept must never stop a post being analysed
        logger.warning("Could not keep the date of a release: %s", exc)
        return ""


def _announced_for(app, urls) -> str:
    """The day and hour the page of this post was announced for, when it was."""
    return next((at for url in list(urls or [])[:3] if (at := drop_items.opens_at(app.state.session_factory, url))), "")


_running: set[asyncio.Task] = set()


def _in_background(work) -> None:
    task = asyncio.get_running_loop().create_task(work)
    _running.add(task)  # asyncio itself does not hold on to it
    task.add_done_callback(_running.discard)


def _ask_ebay_first(worker_pool, settings, comps_api, lead) -> bool:
    """A big price cut about to be told with a guess (services/price_cuts.py), and searches for such are left today. (A channel that never gets one: told at once.)"""
    cuts, guard = getattr(worker_pool, "price_cuts", None), worker_pool.fast_price.guard
    return cuts is not None and guard is not None and lead.kind == "deal" and not settings.deal_ai_enabled and comps_api is not None and comps_api.paid_plan \
        and guard.cut_searches_left() > 0 and not worker_pool.fast_price.never(lead.channel_name) and cuts.worth_a_look(lead)


async def _tell_price_cut(worker_pool, lead) -> None:
    if told := await worker_pool.price_cuts.consider(lead):
        worker_pool.stats["price_cut_told"] += 1
        worker_pool.blocked.add(lead.channel_name, "told_price_cut", post_title(lead.unified_text), lead.unified_text, f"told the user, {told}")  # for the daily check


async def _tell_edition(worker_pool, lead) -> None:
    if told := await worker_pool.new_release.consider(lead):
        worker_pool.stats["new_release_told"] += 1
        worker_pool.blocked.add(lead.channel_name, "told_new_release", post_title(lead.unified_text), lead.unified_text, f"told the user, {told}")


def _too_weak(app, channel: str, lead, post, lane_room: bool) -> str:
    """Why a channel that has not proven itself gets no price check for this post on arrival, or "". The same for an ordinary post
    and for one with raffle words."""
    comps_api = getattr(app.state, "comps_api", None)
    if is_clothing_post(lead.unified_text, list(lead.urls or [])) and not worn_edge(lead.unified_text, list(lead.urls or [])):
        return "clothes_in_weak_channel"
    if comps_api is not None and comps_api.paid_plan and not comps_api.has_spare() and not lane_room and post is not None and lead_priority(
            channel, lead.unified_text[:800], post.price) < app.state.settings.backlog_min_priority:
        return "searches_kept_for_better_posts"  # most of the day's searches go to posts more likely to pay
    return ""


def _priced_twin(app, db, payload: IngestPayload, runtime):
    """The same post as an ordinary lead, when it names a product, its price and the shop's page: real eBay sales can price that
    at once, and nothing is lost if the raffle words were about something else. None when it does not, when an ordinary post of it
    would be left out too, or when that offer has been priced already today."""
    lead, _ = normalize_ingest_payload(payload)
    if lead is None:
        return None
    text, urls = lead.unified_text, list(lead.urls or [])
    post = read_monitor_post(text, urls)
    if post is None or not (post.title and post.price):
        post = read_plain_post(text, urls)
    if post is None or not (post.title and post.price and post.product_url):
        return None
    if not is_hyped_offer(post.title, post.product_url, text):
        if is_bulky(post.title) or is_sold_out(text) or no_margin_at_rrp(text, urls, runtime, payload.channel_name):
            return None
        memory, channel = getattr(app.state.worker_pool, "product_memory", None), payload.channel_name
        if not app.state.settings.deal_ai_enabled and not app.state.channel_picker.is_proven(channel) and not is_release_box(full_title(post.title, text, post.product_url)) \
                and not (memory is not None and memory.knows(text)) and _too_weak(app, channel, lead, post, _lane_room(app.state.worker_pool, channel, post, text)):
            return None
    lead.dedup_hash, *lead.extra_hashes = _as_draw(lead, claim=True)  # the same page open to everybody a few hours later is news, not a repeat
    return lead if claim_lead_if_new(db, lead) else None


def _release_box(post, text: str) -> bool:
    """A new hobby box, also one whose own shop leaves "Hobby Box" out."""
    return post is not None and is_release_box(full_title(post.title, text, post.product_url))


def _under_the_draw(db, lead, post) -> bool:
    """This post names a lower price than today's draws or invitations of its page."""
    post = post or read_plain_post(lead.unified_text, list(lead.urls or []))
    if post is None or not post.price or not lead.canonical_url:
        return False
    rows = db.execute(select(Raffle.entry_url, Raffle.retail_price_gbp).where(
        Raffle.created_at >= datetime.now(timezone.utc) - timedelta(hours=24), Raffle.source != "radar", Raffle.retail_price_gbp > 0)).all()
    asked = [price for url, price in rows if _shop_page(url) == _shop_page(lead.canonical_url)]
    return bool(asked) and post.price < min(asked) - 0.01


def _as_draw(lead, *, claim: bool = False) -> list[str]:
    """The same words at another shop are no repeat of a draw: they count for its own shop, or where a link does not say which shop it is."""
    keys, shop = [lead.dedup_hash, *lead.extra_hashes], known_shop(lead.canonical_url or "")
    if claim:
        keys += [f"{shop}|{h}" for h in keys]
    elif shop:
        keys = [keys[0], *(f"{at}|{h}" for at in (shop, "") for h in keys)]
    return [hashlib.sha256(f"invitation|{h}".encode()).hexdigest() for h in keys]


def _lane_room(worker_pool, channel: str, post, text: str) -> bool:
    """A post of a resell lane that has an edge, while that lane may still search: it is priced on arrival, whatever the other
    weak channels have used (services/search_guard.py)."""
    guard = worker_pool.fast_price.guard
    return guard is not None and post is not None and bool(post.title) and guard.lane_room(channel, post.title, post.product_url) \
        and not why_not_worth(post.title, post.price, old_price(post, text), post.product_url)


async def _handle_payload(app, payload: IngestPayload) -> dict:
    settings = app.state.settings
    session_factory = app.state.session_factory
    worker_pool = app.state.worker_pool

    worker_pool.channels.record(payload.channel_id, payload.channel_name, "received")

    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings)
        if is_ignored_channel(payload.channel_name, runtime_settings.ignored_channel_set):
            worker_pool.stats["ingest_ignored_channel"] += 1
            return {"status": "ignored", "reason": "ignored_channel"}
        picker, budget = app.state.channel_picker, getattr(app.state, "ai_budget", None)
    shop_post = payload.guild_name == SHOP_GUILD and bool(shop_bucket(payload.channel_name))  # from our own shop watchers
    if not shop_post:
        recent = getattr(app.state, "recent_products", None)
        if recent is None:
            from app.services.recent_products import RecentProducts

            recent = RecentProducts()
            app.state.recent_products = recent
        payload, _ = recent.enrich_staff_payload(payload)
        recent.remember_payload(payload)
    # Raffles/ballots have no buy price yet: route them before the price/chatter/channel filters.
    # Shoes/tickets are excluded inside raffle_lead; channels skipped by name (shoes, chat...) or by the admin stay out.
    raffle = None if shop_post else raffle_lead(payload) or invite_lead(payload)
    if raffle is not None and draw_is_over(raffle.unified_text) and none_left(raffle.unified_text):
        raffle = None  # "The ballot has ended", "register your interest to hear when it is back", and nothing to buy: neither a draw nor an offer
    if not shop_post and (kept := _topps_dates(app, payload)):  # before the watchlist: nobody can buy it yet
        worker_pool.stats["ingest_release_calendar"] += 1
        return {"status": "ignored", "reason": "release_calendar", "why": kept}
    if not shop_post:  # they check the watchlist themselves
        _check_watchlist(app, payload, draw=raffle is not None)
    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings)

        if raffle is not None:
            _, why = picker.decide(payload.channel_id, payload.channel_name, payload.category_name)
            if why.startswith("skip") or why == "skipped by admin":
                worker_pool.stats["ingest_raffle_not_watched"] += 1
                return {"status": "ignored", "reason": "not_watched"}
            shown = read_monitor_post(raffle.unified_text, list(raffle.urls or []))
            if shown is None or not shown.price:  # typed by hand
                shown = read_plain_post(raffle.unified_text, list(raffle.urls or []))
            raffle.shown_price = (shown.price if shown is not None else 0) or 0
            if invitation_told(db, raffle, raffle.shown_price or None):
                worker_pool.stats["ingest_invitation_told"] += 1
                return {"status": "ignored", "reason": "invitation_told"}
            if not claim_lead_if_new(db, raffle):
                worker_pool.stats["ingest_raffle_duplicate"] += 1
                return {"status": "ignored", "reason": "duplicate_24h"}
            raffle.twin = _priced_twin(app, db, payload, runtime_settings)
            queued = worker_pool.enqueue_nowait(raffle)
            worker_pool.channels.record(payload.channel_id, payload.channel_name, "raffles")
            worker_pool.stats["ingest_raffle_queued" if queued else "ingest_queue_full"] += 1
            return {"status": "queued" if queued else "ignored", "reason": "raffle"}

        free_only = ""  # set => screen for free (eBay only) instead of paying for AI
        if shop_post:
            pass  # filtered already, and capped by the search guard
        elif not picker.should_watch(payload.channel_id, payload.channel_name, payload.category_name):
            if not picker.free_watch_only(payload.channel_id, payload.channel_name, payload.category_name):
                worker_pool.stats["ingest_not_watched"] += 1
                return {"status": "ignored", "reason": "not_watched"}
            free_only = "below_bar_channel"
        elif (
            settings.deal_ai_enabled  # without AI there is no AI budget to protect: every watched post is priced
            and budget is not None
            and picker.any_proven
            and not picker.is_proven(payload.channel_name)
            and budget.used_share() >= settings.unproven_budget_share
        ):
            # the rest of this hour's AI allowance is kept for channels that have produced £30+ deals
            free_only = "budget_kept_for_proven"

        text, urls = flatten_payload(payload)
        worker_pool.channels.note_price(payload.channel_id, payload.channel_name, text, urls)
        lead, ignore_reason = normalize_ingest_payload(payload)
        if lead is None:
            worker_pool.stats[f"ingest_{ignore_reason or 'filtered'}"] += 1
            return {"status": "ignored", "reason": ignore_reason or "filtered"}

        # before the claim: the post that says it is in stock must not count as a repeat. (Our own shop watchers know what a shop has)
        post, early = read_monitor_post(lead.unified_text, list(lead.urls or [])), False
        title = _title_of(lead.unified_text, list(lead.urls or []))
        coming = still_to_come(title, lead.unified_text, known=_announced_for(app, [post.product_url] if post else lead.urls)) if not shop_post and is_worn(title) else None  # a shoe or garment: "Dropping today 11am"
        if is_sold_out(lead.unified_text) or coming is not None or not shop_post and nothing_left(lead.unified_text):
            if coming is None and (shop_post or not is_announced_edition(post, lead.unified_text)):
                worker_pool.stats["ingest_sold_out"] += 1
                return {"status": "ignored", "reason": "sold_out"}
            early = True
            at = coming.at if coming is not None else ""
            lead.dedup_hash, lead.extra_hashes = _announced(lead.dedup_hash, at), [_announced(h, at) for h in lead.extra_hashes]  # a notice of its own, and no repeat when it is there

        if shop_post:
            _price_in_hash(payload, lead, post)
        page_prices = getattr(app.state, "page_prices", None)
        if page_prices is not None and post is not None:  # before the claim: a repeat at another price is news for the card
            named = full_title(post.title, lead.unified_text, post.product_url) or post.title  # as its deal is called: with the size
            page_prices.note(post.product_url, named, post.price, parse_posted(payload.timestamp))
        from app.services.channel_picker import is_focus_channel

        if is_focus_channel(payload.channel_name, payload.category_name):
            # A skipped/unpriced monitor post from another channel must not block a staff #online-flips write-up
            lead.dedup_hash = hashlib.sha256(f"online-flips|{lead.dedup_hash}".encode()).hexdigest()
            lead.extra_hashes = [hashlib.sha256(f"online-flips|{h}".encode()).hexdigest() for h in lead.extra_hashes]
        # another monitor's post of a draw or an invitation that does not say it is one: news only when it says that anybody can buy it, or a lower price
        if (not says_on_sale(lead.unified_text) and is_duplicate_within_24h(db, _as_draw(lead)) and not _under_the_draw(db, lead, post)) or not claim_lead_if_new(db, lead):
            worker_pool.stats["ingest_duplicate_24h"] += 1
            return {"status": "ignored", "reason": "duplicate_24h"}
        account, lane_room = getattr(app.state, "comps_api", None), _lane_room(worker_pool, payload.channel_name, post, lead.unified_text)
        waits = account is not None and account.paid_plan and account.on_pace() <= 0 and not picker.is_proven(payload.channel_name) and not lane_room \
            and not _release_box(post, lead.unified_text)
        if not shop_post and (waits or worker_pool.fast_price.never(payload.channel_name)):
            leave_for_others(db, lead)  # no search here just now, and monitors post to several channels in the same second

        if is_bulky(post_title(lead.unified_text) or lead.unified_text[:160]):
            worker_pool.stats["ingest_bulky"] += 1  # furniture, big appliances: not a small postable flip
            return {"status": "ignored", "reason": "bulky"}

        if gwp_or_rip := is_gwp_or_live_rip(post_title(lead.unified_text) or lead.unified_text[:160]):
            worker_pool.stats[f"ingest_{gwp_or_rip}"] += 1
            return {"status": "ignored", "reason": gwp_or_rip}

        if post_is_accessory(lead.unified_text):
            worker_pool.stats["ingest_lego_accessory"] += 1  # a light kit or display case for a set, not the set
            return {"status": "ignored", "reason": "lego_accessory"}

        if early:  # told without an eBay search: nobody can buy it yet, and the day it is there it gets one
            worker_pool.stats["ingest_announced"] += 1
            if getattr(worker_pool, "new_release", None) is not None:
                _in_background(_tell_edition(worker_pool, lead))
            return {"status": "ignored", "reason": "announced"}

        price_drop = False
        history = getattr(app.state, "price_history", None)
        if history is not None and post is not None and post.product_url and post.price:
            told = full_title(post.title, lead.unified_text, post.product_url)  # "Size: 24cm": the price check asks for it by this name too
            signal = history.observe(post.product_url, told or post.title, post.retailer, post.price, post.was_price, shop_post=shop_post, unclear=not told)
            if signal is not None:
                lead.price_signal = signal.text[:160]
                price_drop = signal.strong  # this shop, or the others, normally charge far more: worth a proper look
                if price_drop:
                    worker_pool.stats["ingest_price_drop"] += 1
                    free_only = ""

        memory = getattr(worker_pool, "product_memory", None)
        known = memory is not None and memory.knows(lead.unified_text)
        if known:
            free_only = ""  # checked recently: the worker answers from memory, no AI or eBay lookup needed
            worker_pool.stats["ingest_known_product"] += 1
        elif not price_drop and not shop_post and not picker.is_proven(payload.channel_name) and \
                no_margin_at_rrp(lead.unified_text, list(lead.urls or []), runtime_settings, payload.channel_name):
            worker_pool.stats["ingest_no_margin_at_rrp"] += 1  # cannot clear the bar even at the shop's old price
            return {"status": "ignored", "reason": "no_margin_at_rrp"}

    comps_api = getattr(app.state, "comps_api", None)
    if not settings.deal_ai_enabled and not known and not price_drop and not shop_post and not picker.is_proven(payload.channel_name):
        weak = _too_weak(app, payload.channel_name, lead, post, lane_room)
        if weak == "clothes_in_weak_channel":
            worker_pool.stats["ingest_weak_channel_clothes"] += 1
            return {"status": "ignored", "reason": weak}
        free_only = free_only or weak
    from app.services.active_flips import is_restock_post

    af = getattr(app.state, "active_flips", None)
    active_restock = bool(
        af is not None
        and post is not None
        and is_restock_post(lead.unified_text, payload.channel_name)
        and af.matches(post.title, lead.unified_text, payload.channel_name)
    )
    fn = getattr(app.state, "flip_notes", None)
    online_flip_match = bool(fn is not None and post is not None and fn.of(post.title, post.product_url or ""))
    if free_only and not settings.deal_ai_enabled and comps_api is not None and (
            comps_api.has_spare() or lane_room
            or (post is not None and (is_hyped_offer(post.title, post.product_url or "", lead.unified_text) or _release_box(post, lead.unified_text) or active_restock or online_flip_match)
                and comps_api.paid_plan)):
        # weaker channels are priced on arrival too, while the searches let out so far today allow it. A hyped post, active-flips
        # restock, or #online-flips write-up match always goes to the worker ahead of ordinary posts (within existing daily caps and the 60% reserve)
        free_only = ""
        worker_pool.stats["ingest_weak_channel_checked_now"] += 1
    if free_only and _ask_ebay_first(worker_pool, settings, comps_api, lead):
        free_only = ""  # the worker asks eBay, and tells it as before when no search may be had
        worker_pool.stats["ingest_big_cut_checked_first"] += 1
    if free_only:
        with session_factory() as db:
            leave_for_others(db, lead)  # no real price check here: a proven channel's post of the same offer still gets one
        screener = app.state.free_screener
        started = settings.free_screen_per_hour > 0 and screener.submit(lead)
        if getattr(worker_pool, "price_cuts", None) is not None:
            _in_background(_tell_price_cut(worker_pool, lead))  # no search is left for it: a very deep cut is told without one
        worker_pool.stats[f"ingest_free_screen_{free_only}" if started else f"ingest_skipped_{free_only}"] += 1
        return {"status": "screening" if started else "ignored", "reason": free_only}

    queued = worker_pool.enqueue_nowait(lead)
    if queued:
        worker_pool.channels.record(payload.channel_id, payload.channel_name, "queued")
    worker_pool.stats["ingest_queued" if queued else "ingest_queue_full"] += 1
    if not queued:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Analysis queue is temporarily full.",
        )

    logger.info("Queued lead from #%s (%s)", lead.channel_name, lead.canonical_url or lead.item_fingerprint[:60])
    return {
        "status": "queued",
        "dedup_hash": lead.dedup_hash,
        "channel_name": lead.channel_name,
    }

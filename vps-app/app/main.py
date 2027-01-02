"""FastAPI application factory and lifespan manager for the VPS Deal Analyzer."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.templating import Jinja2Templates

from app.config import Settings, get_settings
from app.database import build_session_factory, create_app_engine, init_db
from app.routers import auth_routes, dashboard, devices, ingest, integrations as integrations_router, ledger, oauth_mail, scan, settings as settings_router
from app.routers import backlog as backlog_router
from app.routers import pwa as pwa_router
from app.routers import raffles as raffles_router
from app.services.inbound_mail import InboundSMTPServer
from app.services.mail_queue import MailQueue
from app.services.checkout import cart_link, codes_of
from app.services.code_price import code_note, needs_unposted_code
from app.services.model_check import model_note
from app.services.links import ebay_sold_query_url, ebay_sold_url, marketplace_from_url
from app.services.integrations import apply_overrides, capture_env_defaults, reseal
from app.services.forwarder_status import ForwarderMonitor
from app.services.freeze_watch import FreezeWatch
from app.services.link_checker import LinkCheckScheduler, link_badge, time_ago
from app.services.price_basis import price_basis
from app.services.remote_fetch import RemoteFetchBroker, set_remote_fetcher
from app.services.notifier import send_admin_alert, send_user_alert
from app.services.ai_budget import AIBudget
from app.services.channel_picker import ChannelPicker
from app.services.claude_backlog import ClaudeBacklog
from app.services.ebay_browse import EbayBrowse
from app.services.market_prices import MarketPrices
from app.services.apify_sold import ApifySold
from app.services.free_screen import FreeScreener
from app.services.raffles import RaffleScanner, raffle_alert_text, users_to_alert
from app.services.release_radar import ReleaseRadar
from app.services.tax import uk_day
from app.services.research import MarketResearchEngine
from app.services.order_importer import MailSyncScheduler, OrderEmailExtractor
from app.services.worker import pipeline_status, DealWorkerPool, get_admin_user_id, get_or_create_runtime_settings, raise_profit_bar_once, snapshot_settings

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def create_app(
    custom_settings: Settings | None = None,
    custom_research_engine: MarketResearchEngine | None = None,
    custom_order_extractor: OrderEmailExtractor | None = None,
) -> FastAPI:
    app_settings = custom_settings or get_settings()

    logging.basicConfig(
        level=getattr(logging, app_settings.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )
    for name in ("httpx", "httpcore"):  # they log whole addresses, and Telegram's and Discord's hold the secret
        logging.getLogger(name).setLevel(logging.WARNING)
    from app.protect import Pace, Protect, SignInGuard, use_no_published_secret

    use_no_published_secret(app_settings)

    engine = create_app_engine(app_settings.database_url)
    session_factory = build_session_factory(engine)
    init_db(engine, app_settings)  # additive migrations + admin bootstrap; existing deals preserved
    with session_factory() as db:
        raise_profit_bar_once(db, app_settings)
    reseal(session_factory, app_settings)
    env_integration_defaults = capture_env_defaults(app_settings)
    apply_overrides(session_factory, app_settings, env_integration_defaults)  # admin-set keys beat .env

    research_engine = custom_research_engine or MarketResearchEngine(app_settings)
    worker_pool = DealWorkerPool(
        session_factory=session_factory,
        settings=app_settings,
        research_engine=research_engine,
        concurrency=app_settings.worker_concurrency,
    )
    order_extractor = custom_order_extractor or OrderEmailExtractor(app_settings)
    mail_scheduler = MailSyncScheduler(session_factory, app_settings, order_extractor)
    mail_queue = MailQueue(session_factory, order_extractor)
    smtp_server = InboundSMTPServer(session_factory, app_settings, mail_queue)
    link_checker = LinkCheckScheduler(session_factory, app_settings)

    async def _forwarder_alert(title: str, body: str) -> None:
        await send_admin_alert(app_settings, session_factory, title=title, body=body)

    forwarder_monitor = ForwarderMonitor(alert=_forwarder_alert, path=Path(app_settings.version_file_path).with_name("forwarder_status.json") if app_settings.version_file_path else None)
    from app.services.backups import Backups

    backups = Backups(app_settings, alert=lambda title, body: send_admin_alert(app_settings, session_factory, title=title, body=body))

    def _feed_min_profit() -> float:
        with session_factory() as db:
            return float(get_or_create_runtime_settings(db, app_settings).min_net_profit_gbp or 0.0)

    from app.services.channel_picker import set_priority_channels

    set_priority_channels(app_settings.priority_channels)
    channel_picker = ChannelPicker(session_factory, enabled=app_settings.channel_auto_select, min_profit=_feed_min_profit)
    def _feed_runtime():
        with session_factory() as db:
            return snapshot_settings(get_or_create_runtime_settings(db, app_settings))

    free_screener = FreeScreener(app_settings, worker_pool, _feed_runtime)

    async def _raffle_alert(raffle, kind: str = "") -> bool:
        title, body = raffle_alert_text(raffle, kind=kind)
        sent = False
        with session_factory() as db:
            targets = users_to_alert(db, app_settings, raffle)
            main_admin = get_admin_user_id(db)
        for user, rt in targets:
            topic = (rt.ntfy_topic or "").strip() or (app_settings.ntfy_topic if user.id == main_admin else "")
            try:
                if await send_user_alert(
                    app_settings, session_factory, user_id=user.id, topic=topic, title=title, body=body,
                    click_url=f"{app_settings.normalized_base_url}/raffles?show={raffle.id}#raffle-{raffle.id}",
                    links=[("Open shop page", raffle.entry_url or "")],
                ):
                    sent = True
                    drop_items.told_draw(session_factory, raffle.id, user.id)
            except Exception:  # one person's settings must not cost the others the alert
                logging.getLogger("resell-intel.main").exception("Raffle alert failed for user %s", user.id)
        return sent

    from app.services.links import ebay_on_sale_url, ebay_sold_query_url as _sold_query_url
    from app.services import sent_alerts
    from app.services.mutes import is_muted
    from app.services.watchlist import Watchlist, hit_alert
    from sqlalchemy import select

    from app.models import Drop, User
    from app.services import drop_board, drop_items
    from app.services.scarcity import artist_list

    async def _watch_alert(hit) -> bool:
        title, body = hit_alert(hit)
        name = hit.term if hit.source in ("unsold", "drop") else hit.title
        with session_factory() as db:
            user = db.get(User, hit.user_id)
            if user is None or (hit.source and is_muted(db, user.id, name, hit.url)):  # what they typed in themselves still alerts
                return False
            rt = get_or_create_runtime_settings(db, app_settings, user.id)
            is_admin = user.id == get_admin_user_id(db)  # the first admin owns the shared alert channels
            topic = (rt.ntfy_topic or "").strip() or (app_settings.ntfy_topic if is_admin else "")
            priced_for = snapshot_settings(rt)
        home, why = app_settings.normalized_base_url, ""
        if hit.source == "retiring":  # one to hold may well lose money today: said at once, for a phone shows only the first lines
            def _as_a_hold():
                return (long_holds.at_price(hit.user_id, priced_for, hit.title, hit.url, hit.price_gbp, hit.shop),
                        sent_alerts.worth_today(auction_hunter.book, priced_for, hit.user_id, hit.title, hit.price_gbp))

            try:
                hold, now = await asyncio.wait_for(asyncio.to_thread(_as_a_hold), 30.0)  # to keep for years: half a minute costs nothing
            except Exception as exc:  # not known in time, or not at all: the alert does not wait for it
                logging.getLogger("resell-intel.main").info("No price for today in an alert: %s", exc.__class__.__name__)
                hold, now = None, ""
            if hold is not None:
                why = f"{home}/holds/{hold.number}"
            name, _, rest = body.partition("\n")
            body = "\n".join(part for part in (name, hold.in_short() if hold else "", now, rest) if part)
        shelf = "retiring" if hit.source == "retiring" else "deal" if hit.source == "cut" else "release" if hit.source in ("limited", "unsold", "drop") else "watchlist"
        several = hit.source == "drop" and hit.price_gbp is None  # a whole list of records (services/vinyl_drops.py)
        sent = await send_user_alert(
            app_settings, session_factory, user_id=hit.user_id, topic=topic, title=title, body=body,
            click_url=home + (hit.page or "/watchlist") if hit.page or not hit.url else hit.url,  # (kept, a tap opens it under Past alerts)
            about=sent_alerts.About(title="" if several else name, url=hit.url, price=hit.price_gbp, shelf=shelf, open_here=not hit.page, items=list(hit.items)),
            kind="limited" if hit.source in ("limited", "cut") or hit.quiet else "watchlist",  # nobody knows what it is worth: not as loud as a hit
            codes=list(hit.codes),
            links=[("Checkout", hit.cart_url), ("Open shop page" if hit.later else "Buy", hit.url), *([("Why hold it", why)] if why else []), ("eBay now", ebay_on_sale_url(hit.term)) if hit.source in ("limited", "unsold", "drop")  # nothing sold yet
                   else ("eBay sold", _sold_query_url(hit.term if not hit.term.lower().startswith("http") else hit.title)),
                   ("Long-term holds", home + "/holds") if hit.source == "retiring" else ("Past alerts", home + "/alerts/sent?shelf=deal") if hit.source == "cut" else ("My watchlist", home + "/watchlist")],
            also_admin_channels=is_admin,
        )
        if sent and hit.url and not hit.later and hit.source not in ("limited", "unsold", "drop"):  # (those note it themselves)
            drop_items.told_page(session_factory, [(hit.url, hit.title)], hit.user_id)
        return sent

    async def _holding_alert(user_id: int, title: str, body: str, sure: bool, number: int = 0) -> bool:
        """A holding reached the price its owner wants."""
        return await _own_alert(user_id, title, body, "/holdings" + (f"#holding-{number}" if number else ""), "My holdings", "holding")

    async def _many_hits_alert(user_id: int, title: str, body: str, hits: list) -> bool:
        retiring = all(hit.source == "retiring" for hit in hits)
        about = sent_alerts.About(shelf="retiring" if retiring else "watchlist", open_here=True,
                                  items=[(hit.title + (f": £{hit.price_gbp:.2f}" if hit.price_gbp is not None else ""), hit.url) for hit in hits])
        sent = await _own_alert(user_id, title, body, "/holds" if retiring else "/watchlist", "Long-term holds" if retiring else "My watchlist", "watchlist", about=about)
        if sent and not retiring:
            drop_items.told_page(session_factory, [(hit.url, hit.title) for hit in hits if hit.url], user_id)
        return sent

    async def _drop_alert(user_id: int, title: str, body: str, drops: list[int]) -> bool:
        """Something goes on sale at a set time (services/drop_calendar.py), one or several at once."""
        with session_factory() as db:
            url = (db.execute(select(Drop.url).where(Drop.id == drops[0])).scalar() or "") if len(drops) == 1 else ""
        return await _own_alert(user_id, title, body, drop_board.page_of(f"d{n}" for n in drops), "Coming drops", "drop", url)

    async def _own_alert(user_id: int, title: str, body: str, path: str, label: str, kind: str, url: str = "", about: sent_alerts.About | None = None) -> bool:
        """To one user's own phone, and the shared alert channels when it is the main admin. A tap opens our own page; ``url``, the shop's, is a button."""
        with session_factory() as db:
            rt = get_or_create_runtime_settings(db, app_settings, user_id)
            is_admin = user_id == get_admin_user_id(db)
            topic = (rt.ntfy_topic or "").strip() or (app_settings.ntfy_topic if is_admin else "")
        page = app_settings.normalized_base_url + path
        return await send_user_alert(app_settings, session_factory, user_id=user_id, topic=topic, title=title, body=body, click_url=page,
                                     kind=kind, links=[("Shop page", url), (label, page)], also_admin_channels=is_admin, about=about)

    watchlist = Watchlist(session_factory, notify=_watch_alert, path=Path(app_settings.version_file_path).with_name("watchlist_alerts.json"))
    watchlist.tell = _many_hits_alert
    sent_alerts.first_fill(session_factory)

    def _muted_hit(hit) -> bool:
        with session_factory() as db:
            return is_muted(db, hit.user_id, hit.title, hit.url)

    def _not_wanted_hit(hit) -> str:
        """Why a LEGO set to hold is not worth an alert. One that costs too much for that stays on the page of long-term holds."""
        with session_factory() as db:
            priced_for = snapshot_settings(get_or_create_runtime_settings(db, app_settings, hit.user_id))
        return long_holds.not_wanted(hit.user_id, priced_for, hit.title, hit.url, hit.price_gbp)

    watchlist.muted, watchlist.not_wanted = _muted_hit, _not_wanted_hit

    raffle_scanner = RaffleScanner(app_settings, session_factory, research_engine, notify=_raffle_alert)
    worker_pool.raffle_scanner = raffle_scanner
    from app.services.product_memory import ProductMemory

    worker_pool.product_memory = ProductMemory(session_factory)
    release_radar = ReleaseRadar(app_settings, session_factory, research_engine, raffle_scanner)
    ai_budget = AIBudget(app_settings, session_factory, alert=_forwarder_alert)
    if getattr(research_engine, "budget", None) is None:
        research_engine.budget = ai_budget  # every Gemini call is costed and capped at AI_MONTHLY_BUDGET_USD
    if getattr(order_extractor, "budget", "missing") is None:
        order_extractor.budget = ai_budget
    def _ai_paused() -> bool:
        budget = getattr(research_engine, "budget", None)
        return budget is not None and hasattr(budget, "can_call") and not budget.can_call(search=False)

    claude_backlog = ClaudeBacklog(app_settings, session_factory, ai_paused=_ai_paused, is_proven=channel_picker.is_proven)
    free_screener.backlog = claude_backlog
    from app.services import ebay_uk as _ebay_uk

    _ebay_uk.PAGE_READS, _ebay_uk.DIRECT_FALLBACK = app_settings.ebay_page_reads, app_settings.ebay_direct_fallback
    apify_sold = ApifySold(app_settings)
    _ebay_uk.APIFY = apify_sold
    from app.services.compsapi import CompsApi

    comps_api = CompsApi(app_settings)
    from app.services.stockx_check import StockxCheck

    stockx_check = StockxCheck(comps_api)

    def _admin_count() -> int:
        with session_factory() as db:
            return db.query(User).filter(User.is_admin.is_(True)).count()

    _ebay_uk.COMPSAPI = comps_api
    from app.services.market_check import MarketCheck

    market_check = MarketCheck(comps_api, app_settings, session_factory)
    from app.services.search_guard import SearchGuard

    from app.services.active_flips import ActiveFlips

    active_flips = ActiveFlips(Path(app_settings.version_file_path).with_name("active_flips.json") if app_settings.version_file_path else None)
    search_guard = SearchGuard(app_settings, session_factory, is_proven=lambda name: channel_picker.is_proven(name))
    search_guard.active_flips = active_flips
    worker_pool.fast_price.guard = search_guard
    comps_api.set_aside, comps_api.spare_used = search_guard.set_aside, search_guard.spare_used
    comps_api.shops_now = search_guard.shops_now
    market_check.guard = search_guard
    from app.services.search_log import SearchLog

    search_log = SearchLog(session_factory)  # what every paid search was for and what came of it (the Analytics page)
    worker_pool.search_log = market_check.log = search_log
    worker_pool.market_check = market_check
    worker_pool.backlog = claude_backlog
    claude_backlog.market_check = market_check
    free_screener.browse = EbayBrowse(app_settings)
    free_screener.market = MarketPrices(app_settings)
    # A lead the workers had to drop for budget gets the free eBay screen; promising ones wait for Claude
    worker_pool.on_budget_skip = lambda lead: _ai_paused() and free_screener.submit(lead)
    remote_fetch = RemoteFetchBroker()
    set_remote_fetcher(remote_fetch)  # eBay lookups go via the Proxmox LXC's home connection when it's polling

    repriced: dict = {}
    hidden_second_hand: dict = {}
    hidden_ebay_tracker: dict = {}
    feed_sweep: dict = {}
    reported_dead: dict = {}
    lego_recheck: dict = {}
    brand_recheck: dict = {}
    renamed_products: dict = {}
    speed_counted: dict = {}
    confidence_filled: dict = {}
    freeze_watch = FreezeWatch()
    postage_repriced: dict = {}

    from app.routers.ingest import forget_shop_post, handle_payload
    from app.services.deal_feeds import DealFeeds

    async def _feed_handle(payload):
        application.state.server_compare.hear(OWN, payload)
        return await handle_payload(application, payload)

    deal_feeds = DealFeeds(app_settings, _feed_handle)
    from app.services.topps_launches import ToppsLaunches

    topps_launches = ToppsLaunches(app_settings, _feed_handle)
    from app.services.price_history import PriceHistory
    from app.services.reddit_feed import RedditFeed
    from app.services.shop_watch import ShopWatch
    from app.services.sources import apply_switches

    apply_switches(session_factory, app_settings)  # the admin's on/off choices beat .env
    price_history = PriceHistory(session_factory, drop_pct=app_settings.price_drop_pct)
    from app.services.new_release import NewReleaseAlert

    worker_pool.new_release = NewReleaseAlert(app_settings, session_factory, price_history, _watch_alert)
    from app.services.price_cuts import PriceCuts

    worker_pool.price_cuts = PriceCuts(app_settings, session_factory, price_history, _watch_alert)
    from app.services.ask_estimate import AskEstimator

    worker_pool.ask_estimator = worker_pool.fast_price.asks = AskEstimator(app_settings, price_history)
    shop_watch = ShopWatch(app_settings, _feed_handle, watchlist=watchlist, known_which=worker_pool.product_memory.knows_which,
                           guard=search_guard, history=price_history, forget=lambda payload: forget_shop_post(session_factory, payload))
    from app.services import topps_calendar
    from app.services.drop_calendar import DropCalendar

    drop_calendar = release_radar.drops = DropCalendar(app_settings, session_factory, _drop_alert)

    def _muted_drop(user_id: int, title: str, url: str) -> bool:
        with session_factory() as db:
            return is_muted(db, user_id, title, url)

    drop_calendar.muted = _muted_drop

    def _wanted_drop(user_id: int, drop) -> bool:
        """A record whose run nobody gives is told only to those who wait for its artist (services/vinyl_drops.py)."""
        with session_factory() as db:
            artists = artist_list(get_or_create_runtime_settings(db, app_settings, user_id).vinyl_artists)
        return drop_board.is_told(drop, artists) or bool(watchlist.own_entry(user_id, drop.title, drop.url, drop.price_gbp))

    drop_calendar.wants = _wanted_drop
    link_checker.resting = lambda: shop_watch.resting_hosts() | drop_calendar.resting_hosts()
    worker_pool.shop_watch = shop_watch  # gets back a listing whose search was refused or failed
    from app.services.auto_watch import AutoWatch, WeeklySweep

    auto_watch = AutoWatch(session_factory, app_settings, watchlist)
    watchlist.auto_on = lambda: app_settings.auto_watch_enabled
    worker_pool.watchlist, worker_pool.auto_watch = watchlist, auto_watch
    claude_backlog.watchlist, claude_backlog.auto_watch = watchlist, auto_watch
    release_radar.auto_watch = topps_launches.auto_watch = auto_watch
    from app.services.merchant_feeds import MerchantFeeds

    merchant_feeds = worker_pool.merchant_feeds = MerchantFeeds(
        app_settings, session_factory, _feed_handle, price_history, search_guard, watchlist=watchlist, known_which=worker_pool.product_memory.knows_which,
        forget=lambda payload: forget_shop_post(session_factory, payload))
    from app.services.vinyl_drops import VinylDrops

    shop_watch.drops = VinylDrops(app_settings, session_factory, _watch_alert)
    shop_watch.drops.watched = watchlist.own_entry
    from app.services.retiring_lego import RetiringLego

    retiring_lego = release_radar.retiring = RetiringLego(app_settings, auto_watch, watchlist)
    watchlist.retiring_on = lambda: app_settings.retiring_lego_enabled
    watchlist.holds_on = lambda: bool(app_settings.long_term_holds_enabled)
    retiring_lego.remember_watched(session_factory)
    from app.services.lego_facts import LegoFacts

    lego_facts = LegoFacts(app_settings)
    weekly_sweep = WeeklySweep(app_settings, session_factory, auto_watch, search_guard, worker_pool, lambda: shop_watch.weekly_targets(),
                               known_which=worker_pool.product_memory.knows_which)

    from app.services.holdings import HoldingsCheck

    holdings_check = HoldingsCheck(app_settings, session_factory, comps_api, search_guard, alert=_holding_alert,
                                   runtime_for=lambda db, user_id: get_or_create_runtime_settings(db, app_settings, user_id))
    holdings_check.log = search_log

    async def _auction_alert(user_id: int, title: str, body: str, urgent: bool, number: int = 0) -> bool:
        page = f"/auctions?show={number}#auction-{number}" if number else "/auctions"
        return await _own_alert(user_id, title, body, page, "Auctions", "auction" if urgent else "auctions")

    def _auction_limits() -> tuple[int, int]:
        with session_factory() as db:
            row = get_or_create_runtime_settings(db, app_settings)  # the main admin's: the Apify allowance is theirs
            return row.auction_results_per_day, row.auction_checks_per_day

    def _admins(db) -> list[int]:
        from sqlalchemy import select

        from app.models import User

        return list(db.scalars(select(User.id).where(User.is_admin.is_(True)).order_by(User.id)))

    from app.services.apify_auctions import ApifyAuctions
    from app.services.auctions import AuctionHunter
    from app.services.max_bid import PriceBook

    auction_hunter = AuctionHunter(app_settings, session_factory, PriceBook(session_factory), ApifyAuctions(app_settings, apify_sold, _auction_limits),
                                   runtime_for=lambda db, user_id: get_or_create_runtime_settings(db, app_settings, user_id), admins=_admins, alert=_auction_alert)
    shop_watch.drops.book = auction_hunter.book
    from app.services.long_holds import LongHolds

    long_holds = LongHolds(app_settings, retiring_lego, lego_facts, auction_hunter.book)

    async def _weekly_check() -> None:
        auto_watch.expire()
        await weekly_sweep.tick()

    shop_watch.weekly_check, shop_watch.weekly_wants = _weekly_check, weekly_sweep.wants
    merchant_feeds.weekly_wants = weekly_sweep.wants
    reddit_feed = RedditFeed(app_settings, _feed_handle)
    from app.services.sold_compare import SoldCompare

    sold_compare = SoldCompare(apify_sold)

    async def _warm_feed() -> None:
        """The first page after a start works every title out, a second or more: do that here, beside the server and not in its way. The same
        for the sold prices, which the auctions, the long-term holds and their alerts ask for."""
        from app.services.one_card import feed_cards

        def draw() -> None:
            with session_factory() as db:
                feed_cards(db, None)
                admins = _admins(db)
            for user_id in admins:
                auction_hunter.book.prices(user_id)

        try:
            await asyncio.to_thread(draw)
        except Exception as exc:
            logging.getLogger("resell-intel").warning("Preparing the feed failed: %s", exc)

    async def _fill_in_price_keys() -> None:
        """Older price points get their product key a few at a time, so shops can be compared from the first day."""
        await asyncio.sleep(20)
        try:
            while await asyncio.to_thread(price_history.fill_in_keys):
                await asyncio.sleep(1)
        except Exception as exc:
            logging.getLogger("resell-intel").warning("Working out product keys failed: %s", exc)

    async def _fill_in_confidence() -> None:
        """Deals stored before 24 Dec get their price range and confidence, a few at a time."""
        from app.services.valuation import backfill as fill_in_confidence

        await asyncio.sleep(10)
        try:
            while done := await asyncio.to_thread(fill_in_confidence, session_factory):
                confidence_filled["deals"] = confidence_filled.get("deals", 0) + done
                await asyncio.sleep(1)
        except Exception as exc:
            logging.getLogger("resell-intel").warning("Working out price confidence failed: %s", exc)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        try:  # one-off: recent deals re-priced on the realistic-price rule (outliers out, 2 sales -> lower one)
            from app.services.reprice import reprice_once

            repriced.update(reprice_once(session_factory, app_settings) or {})
            from app.services.reprice import hide_second_hand_once

            hidden_second_hand.update(hide_second_hand_once(session_factory, app_settings) or {})
            from app.services.reprice import hide_ebay_tracker_once

            hidden_ebay_tracker.update(hide_ebay_tracker_once(session_factory, app_settings) or {})
            from app.services.reprice import sweep_feed_once

            feed_sweep.update(sweep_feed_once(session_factory, app_settings) or {})
            from app.services.reprice import hide_reported_dead_once

            reported_dead.update(hide_reported_dead_once(session_factory, app_settings) or {})
            from app.services.reprice import drop_stockx_exit, hide_unbranded, recheck_brandless_once, reprice_postage_once

            hide_unbranded(session_factory)
            brand_recheck.update(recheck_brandless_once(session_factory, app_settings) or {})
            drop_stockx_exit(session_factory)
            from app.services.reprice import rekey_products

            renamed_products.update(rekey_products(session_factory, app_settings))
            from app.services.lego import recheck_stored

            lego_recheck.update(recheck_stored(session_factory))
            from app.services.sales_speed import backfill

            speed_counted.update(deals=backfill(session_factory))

            postage_repriced.update(reprice_postage_once(session_factory, app_settings) or {})
            worker_pool.tidy_waiting()
        except Exception as exc:
            logging.getLogger("resell-intel").warning("Re-pricing recent deals failed: %s", exc)
        freeze_watch.start()
        await worker_pool.start()
        await mail_scheduler.start()
        await mail_queue.start()
        await smtp_server.start()
        await link_checker.start()
        await raffle_scanner.start()
        await release_radar.start()
        await claude_backlog.start()
        await forwarder_monitor.start()
        await application.state.server_compare.start()
        await application.state.late_sweep.start()
        await deal_feeds.start()
        await topps_launches.start()
        await retiring_lego.start()
        await lego_facts.start()
        try:
            topps_calendar.first_fill(session_factory, drop_calendar)
        except Exception as exc:  # they come again with their next post
            logging.getLogger("resell-intel.main").warning("Could not take in the kept Topps dates: %s", exc)
        try:
            application.state.flip_notes.first_fill()
        except Exception as exc:
            logging.getLogger("resell-intel.main").warning("Could not take in the kept write-ups of the flips channels: %s", exc)
        await drop_calendar.start()
        await merchant_feeds.start()
        await shop_watch.start()
        await reddit_feed.start()
        await sold_compare.start()
        await holdings_check.start()
        await auction_hunter.start()
        await backups.start()
        comps_api.start_trial()
        stockx_check.start()
        feed_warmed = asyncio.create_task(_warm_feed())
        keys_filled = asyncio.create_task(_fill_in_price_keys())
        confidence_task = asyncio.create_task(_fill_in_confidence())
        try:
            yield
        finally:
            feed_warmed.cancel()
            keys_filled.cancel()
            confidence_task.cancel()
            await freeze_watch.stop()
            await deal_feeds.stop()
            await topps_launches.stop()
            await retiring_lego.stop()
            await lego_facts.stop()
            await drop_calendar.stop()
            await merchant_feeds.stop()
            await shop_watch.stop()
            await reddit_feed.stop()
            await sold_compare.stop()
            await holdings_check.stop()
            await auction_hunter.stop()
            await backups.stop()
            await stockx_check.stop()
            await comps_api.stop()
            worker_pool.channels.flush()
            search_log.flush()
            await application.state.server_compare.stop()
            await application.state.late_sweep.stop()
            await link_checker.stop()
            await raffle_scanner.stop()
            await release_radar.stop()
            await claude_backlog.stop()
            await forwarder_monitor.stop()
            await smtp_server.stop()
            await mail_queue.stop()
            await mail_scheduler.stop()
            await worker_pool.stop()
            engine.dispose()

    application = FastAPI(
        title="UK Reselling & Retail Arbitrage Intelligence",
        version="2.2.0",
        lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,  # a map of every route is of use to nobody here
    )
    application.add_middleware(Protect, settings=app_settings)
    application.state.sign_in_guard = SignInGuard(alert=_forwarder_alert)
    application.state.scan_pace = {True: Pace(app_settings.scans_per_day_admin, 86400), False: Pace(app_settings.scans_per_day, 86400),
                                   "members": Pace(3 * app_settings.scans_per_day, 86400)}

    application.state.settings = app_settings
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.worker_pool = worker_pool
    application.state.research_engine = research_engine
    application.state.order_extractor = order_extractor
    application.state.mail_scheduler = mail_scheduler
    application.state.smtp_server = smtp_server
    application.state.mail_queue = mail_queue
    application.state.link_checker = link_checker
    application.state.forwarder_monitor = forwarder_monitor
    application.state.remote_fetch = remote_fetch
    application.state.ai_budget = ai_budget
    application.state.channel_picker = channel_picker
    application.state.watchlist = watchlist
    from app.services.sneaker_log import SneakerLog

    application.state.sneaker_log = SneakerLog(session_factory, app_settings)
    from app.services.second_server import OWN, ServerCompare

    application.state.server_compare = ServerCompare(session_factory, app_settings)
    from app.services.trainer_pricing import TrainerValueCache, trainer_card_summary

    application.state.trainer_cache = TrainerValueCache(session_factory)
    if getattr(worker_pool, "fast_price", None) is not None:
        worker_pool.fast_price.trainer_cache = application.state.trainer_cache
    from app.services.late_sweep import LateDaySweep

    application.state.late_sweep = LateDaySweep(
        session_factory,
        app_settings,
        worker_pool,
        comps_api,
        trainer_cache=application.state.trainer_cache,
    )
    from app.services import demand, streetwear

    application.state.demand = demand.Demand(session_factory)
    streetwear.bought = application.state.demand.bought  # orders in the checkout logs open a price check
    application.state.price_history = price_history
    from app.services.page_price import PagePrices

    application.state.page_prices = merchant_feeds.page_prices = PagePrices(session_factory)
    from app.services.flip_notes import FlipNotes

    application.state.flip_notes = FlipNotes(session_factory)
    search_guard.flip_notes = application.state.flip_notes
    application.state.shop_watch = shop_watch
    application.state.auto_watch = auto_watch
    application.state.weekly_sweep = weekly_sweep
    application.state.holdings_check = holdings_check
    application.state.auction_hunter = auction_hunter
    application.state.backups = backups
    application.state.reddit_feed = reddit_feed
    application.state.sold_compare = sold_compare
    application.state.comps_api = comps_api
    application.state.stockx_check = stockx_check
    application.state.search_guard = search_guard
    application.state.search_log = search_log
    from app.services.analytics import Analytics

    application.state.analytics = Analytics(session_factory, search_guard, search_log)
    application.state.deal_feeds = deal_feeds
    application.state.topps_launches = topps_launches
    application.state.retiring_lego = retiring_lego
    application.state.lego_facts = lego_facts
    application.state.long_holds = long_holds
    application.state.drop_calendar = drop_calendar
    application.state.active_flips = active_flips
    application.state.merchant_feeds = merchant_feeds
    application.state.free_screener = free_screener
    application.state.raffle_scanner = raffle_scanner
    application.state.release_radar = release_radar
    application.state.claude_backlog = claude_backlog
    application.state.reanalyzing = {}  # deal id -> {done, ok, message} for the report page
    application.state.env_integration_defaults = env_integration_defaults
    application.state.oauth_http_client = None  # tests inject an httpx.AsyncClient(MockTransport)
    application.state.templates = Jinja2Templates(
        directory=str(TEMPLATES_DIR),
        context_processors=[
            lambda req: {"long_term_holds_enabled": bool(getattr(req.app.state.settings, "long_term_holds_enabled", False))}
        ],
    )
    from app.static_files import mount_static

    application.state.templates.env.globals["static_url"] = mount_static(application)
    application.state.templates.env.globals["ebay_sold_url"] = ebay_sold_url
    application.state.templates.env.globals["flips_say"] = application.state.flip_notes.of
    application.state.templates.env.globals["ebay_sold_query_url"] = ebay_sold_query_url
    application.state.templates.env.globals["code_note"] = code_note
    application.state.templates.env.globals["needs_unposted_code"] = needs_unposted_code
    application.state.templates.env.globals["trainer_card_summary"] = (
        lambda deal, rt=None: trainer_card_summary(deal, rt, application.state.trainer_cache)
    )

    def _source_group_badge(deal, is_guest: bool = False) -> dict:
        is_second = (getattr(deal, "guild_name", "") or "").strip().lower() == "second server"
        if is_second:
            configured = (getattr(app_settings, "second_server", "") or "").strip()
            label = configured if (not is_guest and configured) else "Second server"
            return {"label": label, "is_second": True}
        return {"label": "Resell Intel", "is_second": False}

    application.state.templates.env.globals["source_group_badge"] = _source_group_badge
    application.state.templates.env.globals["cart_link"] = cart_link
    application.state.templates.env.globals["codes_of"] = codes_of
    application.state.templates.env.globals["model_note"] = model_note
    application.state.templates.env.globals["price_basis"] = price_basis
    application.state.templates.env.globals["link_badge"] = link_badge
    application.state.templates.env.globals["time_ago"] = time_ago
    application.state.templates.env.globals["uk_day"] = uk_day
    from app.services import alert_tier as _alert_tier
    from app.services.channel_picker import is_priority_channel as _is_priority

    from app.services import stacking

    stacking.BOOK = application.state.discounts = stacking.Discounts(session_factory)
    application.state.templates.env.globals["stack_of"] = stacking.stack_of
    application.state.templates.env.globals["discount_is_old"] = stacking.is_old
    _alert_tier.configure(app_settings, lambda name: channel_picker.is_proven(name) or _is_priority(name),
                          counted_discount=stacking.BOOK.counted_for_priority)
    application.state.templates.env.globals["alert_tier"] = _alert_tier.alert_tier
    from app.services.sales_speed import speed_of as _speed_of
    from app.services.valuation import cautious_net as _cautious_net, confidence_of as _confidence_of

    application.state.templates.env.globals["speed_of"] = _speed_of
    application.state.templates.env.globals["confidence_of"] = _confidence_of
    application.state.templates.env.globals["cautious_net"] = _cautious_net
    application.state.templates.env.globals["price_points"] = price_history.count
    from app.services.postage import deal_parcel

    application.state.templates.env.globals["deal_parcel"] = deal_parcel
    application.state.templates.env.filters["marketplace_label"] = marketplace_from_url
    from app.services.monitor_embed import read_monitor_post

    from app.services.quantity import buy_quantity

    application.state.templates.env.globals["buy_quantity"] = buy_quantity
    application.state.templates.env.globals["monitor_post"] = lambda text: read_monitor_post(text or "")

    @application.head("/health")
    async def healthcheck_head():
        return Response(status_code=200)

    @application.get("/health")
    async def healthcheck() -> dict:
        version_info = app_settings.read_version_info()
        return {
            "status": "ok",
            "git_sha": version_info["git_sha"],
            "queue_depth": worker_pool.queue.qsize(),
            "workers": worker_pool.concurrency,
            "firebase_configured": app_settings.firebase_configured,
            "gemini_configured": bool(app_settings.gemini_api_key),  # presence only, never the value
            "gemini_extraction_model": app_settings.gemini_extraction_model,
            "gemini_research_model": app_settings.gemini_research_model,
            "microsoft_oauth_configured": app_settings.microsoft_configured,
            "inbound_smtp_listening": smtp_server.port is not None,
            "inbound_mail": smtp_server.status(),  # counts and a time only, never addresses or content
            "alert_speed": worker_pool.speed.status(),
            "responsiveness": freeze_watch.status(),
            "fast_price": dict(worker_pool.fast_price.stats),
            "link_checker": link_checker.status(),
            "discord": {k: v for k, v in forwarder_monitor.status().items() if k not in ("guild",)},
            "ebay": {"via_home_online": remote_fetch.online, "last_hour": remote_fetch.stats()},
            "pipeline": pipeline_status(worker_pool),
            "product_memory": dict(worker_pool.product_memory.stats),
            "deal_feeds": deal_feeds.status(),
            "topps_launches": topps_launches.status(),
            "retiring_lego": retiring_lego.status(),
            "lego_facts": lego_facts.status(),
            "drop_calendar": drop_calendar.status(),
            "merchant_feeds": merchant_feeds.status(),
            "watchlist": watchlist.status(),
            "auto_watch": {**dict(auto_watch.stats), "weekly_check": weekly_sweep.status()},
            "holdings": holdings_check.status(),
            "auctions": auction_hunter.status(),
            "backup": backups.health(),
            "price_history": price_history.status(),
            "page_prices": dict(application.state.page_prices.stats),
            "flip_notes": application.state.flip_notes.status(),
            "shop_watch": shop_watch.status(),
            "reddit": reddit_feed.status(),
            "second_server": application.state.server_compare.status(),
            "late_sweep": application.state.late_sweep.status(),
            "ai_budget": ai_budget.status(),
            "channels": channel_picker.summary(),
            "free_screen": free_screener.status(),
            "raffles": raffle_scanner.status(),
            "radar": release_radar.status(),
            "backlog": claude_backlog.status(),
            "apify": apify_sold.status(),
            "compsapi": comps_api.status(),
            "search_guard": search_guard.status(),
            "search_log": search_log.status(),
            "sales_speed_counted": speed_counted or None,
            "market_check": dict(market_check.stats),
            "priced_from_shops": dict(worker_pool.ask_estimator.stats),
            "deals_given_confidence": confidence_filled or None,
            "admin_accounts": _admin_count(),
            "repriced": repriced or None,
            "hidden_second_hand": hidden_second_hand or None,
            "hidden_ebay_tracker": hidden_ebay_tracker or None,
            "feed_sweep": feed_sweep or None,
            "reported_dead": reported_dead or None,
            "lego_recheck": lego_recheck or None,
            "brand_recheck": brand_recheck or None,
            "renamed_products": renamed_products or None,
            "postage_repriced": postage_repriced or None,
            "version": "2.2.0",
        }

    application.include_router(ingest.router)
    application.include_router(pwa_router.router)
    application.include_router(devices.router)
    application.include_router(auth_routes.router)
    application.include_router(dashboard.router)
    application.include_router(settings_router.router)
    application.include_router(ledger.router)
    from app.routers import accounts as accounts_router, discounts as discounts_router, holdings as holdings_router, listing as listing_router

    application.include_router(accounts_router.router)
    application.include_router(discounts_router.router)
    application.include_router(holdings_router.router)
    application.include_router(listing_router.router)
    from app.routers import analytics as analytics_router

    application.include_router(analytics_router.router)
    from app.routers import auctions as auctions_router
    from app.routers import drops as drops_router
    from app.routers import holds as holds_router
    from app.routers import sent_alerts as sent_alerts_router
    from app.routers import watchlist as watchlist_router

    application.include_router(watchlist_router.router)
    application.include_router(holds_router.router)
    application.include_router(sent_alerts_router.router)
    application.include_router(drops_router.router)
    application.include_router(auctions_router.router)
    application.include_router(oauth_mail.router)
    application.include_router(scan.router)
    application.include_router(raffles_router.router)
    application.include_router(backlog_router.router)
    application.include_router(integrations_router.router)

    return application


app = create_app()

"""Application configuration loaded from environment variables."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import logging

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_EXTRACTION_MODEL = "gemini-3.5-flash-lite"
DEFAULT_RESEARCH_MODEL = "gemini-3.8-flash"


def published(value: str) -> bool:
    """Is this a "secret" that anyone can read in the public repository, or none at all?"""
    return not (value or "").strip() or value.strip().startswith("replace_with") or value.strip() in ("dev-ingest-secret", "dev-session-secret-change-me")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_domain: str = "deals.kashjelly.vip"
    public_base_url: str = "https://deals.kashjelly.vip"

    ingest_secret: str = "dev-ingest-secret"
    dashboard_auth_enabled: bool = False
    dashboard_password: str = ""
    session_secret: str = "dev-session-secret-change-me"
    session_secret_made_here: bool = False  # set by protect.use_no_published_secret, never in .env
    session_secret_was: str = ""  # the same: the public example that .env had
    reader_key: str = ""  # when set, the read-only lists for the scheduled tasks (/api/blocked, /api/channels, …) ask for it in X-Reader-Key
    scans_per_day: int = 10  # shelf photos a member may have priced in a day; each can use a paid search and AI money
    scans_per_day_admin: int = 100

    gemini_api_key: str = ""
    # Google AI Studio models (both use GEMINI_API_KEY). The old GEMINI_MODEL / GEMINI_REPORT_MODEL names still work.
    gemini_extraction_model: str = Field(
        default=DEFAULT_EXTRACTION_MODEL,
        validation_alias=AliasChoices("GEMINI_EXTRACTION_MODEL", "GEMINI_MODEL", "gemini_extraction_model"),
    )  # lead extraction, photo match, receipt parsing, shelf-scan vision
    gemini_research_model: str = Field(
        default=DEFAULT_RESEARCH_MODEL,
        validation_alias=AliasChoices("GEMINI_RESEARCH_MODEL", "GEMINI_REPORT_MODEL", "gemini_research_model"),
    )  # Google Search grounded: UK comps, saturation fallback, bundles, raffle/hype checks

    default_min_roi_pct: float = 25.0
    default_min_net_profit_gbp: float = 30.0  # only £30+ per item is worth it
    default_platform_fee_pct: float = 0.0
    default_shipping_gbp: float = 4.50
    default_ignored_channels: str = (
        "general,chat,off-topic,success,feedback,tickets,concerts,shows,events"
    )

    # Native Firebase Cloud Messaging (Admin SDK)
    firebase_service_account_path: str = "/app/firebase-service-account.json"

    # Free self-hosted ntfy on VPS (http://ntfy:80 over aio-vps_aio-net)
    ntfy_base_url: str = "http://ntfy:80"
    ntfy_public_url: str = "https://notify.kashjelly.vip"
    ntfy_topic: str = ""
    ntfy_token: str = ""

    # Optional free Telegram Bot notifications
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_alerts_enabled: bool = True  # only sends once a bot token and chat id are set
    discord_webhook_url: str = ""  # your own server's webhook (Settings → Integrations, or the VPS .env)
    discord_alerts_enabled: bool = True
    # Alert tiers (services/alert_tier.py): HIGH PRIORITY needs this margin plus a reason to trust it
    tier_high_min_profit_gbp: float = 30.0
    tier_high_min_roi_pct: float = 40.0

    # Auto-update & version metadata
    app_git_sha: str = "dev"
    version_file_path: str = "/app/data/version.json"
    update_trigger_path: str = "/app/data/.update-requested"

    # V2 multi-user accounts
    admin_email: str = "admin@kashjelly.vip"
    admin_password: str = ""
    admin_emails: str = ""  # comma-separated: existing accounts to make admin too (.env on the VPS only)
    admin_display_name: str = "Admin"
    registration_invite_code: str = ""
    # Who may sign up: only people with the invite code above. OPEN_REGISTRATION=true lets anyone in.
    open_registration: bool = False

    # Microsoft OAuth2 (Sign in with Microsoft + Outlook/Hotmail order sync)
    ms_client_id: str = ""
    ms_client_secret: str = ""
    ms_redirect_uri: str = "https://deals.kashjelly.vip/auth/microsoft/callback"
    ms_authority: str = "https://login.microsoftonline.com/common/oauth2/v2.0"
    ms_graph_base_url: str = "https://graph.microsoft.com/v1.0"
    token_encryption_key: str = ""
    mail_poll_minutes: int = 15

    # Per-user order forwarding inbox (<token>@orders.kashjelly.vip -> POST /api/inbound-email/{token})
    inbound_email_secret: str = ""
    forwarding_email_domain: str = "orders.kashjelly.vip"
    # Built-in SMTP receiver for forwarded receipts (published on :25 by the compose "mail" profile)
    smtp_inbound_enabled: bool = True
    smtp_inbound_host: str = "0.0.0.0"
    smtp_inbound_port: int = 2525
    smtp_inbound_max_mb: int = 2

    # Periodic buy-link checker: sold / expired deals drop out of the feed
    link_check_enabled: bool = True
    fast_price_enabled: bool = True  # price clear posts straight from eBay sold listings, no AI
    alert_stock_check_enabled: bool = True  # one quick look at the shop page before each alert
    link_check_minutes: int = 30
    link_check_batch: int = 60
    link_check_max_age_days: int = 21

    # Listing photos: identify items from the image (not just the title) and price bundles item by item
    vision_enabled: bool = True
    vision_max_images: int = 2  # each extra photo is more input tokens on every lead
    vision_max_image_mb: float = 6.0
    bundle_max_items: int = 10
    card_postage_gbp: float = 1.20  # large letter + toploader: per parcel when splitting a card bundle

    # Gemini spend control. Google Search grounding is billed per search, so it is the expensive part:
    # it only runs when eBay's own sold results can't price the item, and never past the budget.
    ai_monthly_budget_usd: float = 6.0  # hard cap per calendar month (0 = no cap); the full $10 Pro credit
    # Per-month caps that replace the one above, "YYYY-MM=USD" comma-separated. December 2026 runs on ~£6 of
    # prepaid credit (not the Pro credit), so it is capped lower with headroom for estimate error.
    ai_budget_month_overrides: str = "2026-12=6"
    # Release Radar: grounded web search for upcoming hype releases outside the Discord groups. Weekly, looking
    # 90 days ahead incl. when pre-orders open; only spaced further out if runs cost more than
    # radar_budget_share of the month's AI budget. Short-notice drops still come from the Discord channels.
    # Off by default: a daily Claude research run feeds POST /api/radar/import instead (no Gemini spend).
    radar_enabled: bool = False
    radar_interval_hours: float = 168.0
    radar_budget_share: float = 0.15
    # Key-free feed: the daily research run writes its JSON into this public GitHub issue (only repo collaborators
    # can edit it); the app polls it with ETags (a 304 costs nothing) and imports changes. 0 turns the feed off.
    radar_feed_enabled: bool = True
    radar_feed_repo: str = "kashifameen/resell-intel"
    radar_feed_issue: int = 3
    radar_feed_poll_seconds: int = 300
    # Claude backup while Gemini is paused: promising leads wait in a backlog, Claude's hourly run values them
    # and writes the results to this GitHub issue, which the app polls (no key needed: only collaborators can edit it)
    backlog_enabled: bool = True
    backlog_feed_issue: int = 4
    lego_hunt_feed_issue: int = 5  # daily Claude LEGO hunt writes {"finds": [...]} here (0 = off)
    backlog_max_pending: int = 200
    backlog_expire_hours: int = 24
    backlog_unscreened_min_buy_gbp: float = 10.0  # eBay-unscreened leads cheaper than this rarely clear the bar
    backlog_min_priority: int = 3  # hourly check: a proven channel, or a brand that resells at a sensible price or half off
    # Off (user, 20 Dec): spending earlier days' unspent money mostly buys marginal valuations. >0 turns it back on.
    ai_carry_forward_share: float = 0.0
    ai_search_budget_share: float = 0.5  # search fees may use at most this share of the day's allowance
    ai_input_usd_per_m: float = 0.10  # flash-lite input $/1M tokens (check your AI Studio pricing page)
    ai_output_usd_per_m: float = 0.40  # flash-lite output $/1M tokens
    ai_search_usd: float = 0.035  # per grounded search ($35 / 1,000)
    ai_research_input_usd_per_m: float = 0.50  # research model input $/1M tokens (conservative; check pricing page)
    ai_research_output_usd_per_m: float = 3.00  # research model output $/1M tokens
    skip_search_min_comps: int = 2  # this many matching eBay sold listings => price from them, no AI search
    report_tier2_enabled: bool = False  # second grounded "deep report" on qualifying deals (costs a search each)
    saturation_ai_fallback: bool = False
    # Only analyse channels whose name/category says flips, releases or deals (never shoes/chat); see Settings
    channel_auto_select: bool = True
    # eBay Browse API (official, free developer account): current UK asking prices, the fallback when sold
    # results can't be read. Off until both are set in .env.
    # Apify (caffein.dev/ebay-sold-listings) for real eBay UK sold prices when home can't read eBay. Free plan:
    # $5/month = 1,250 results at $4/1,000. Only for leads the AI accepted that cost at least APIFY_MIN_BUY_GBP.
    apify_token: str = ""
    compsapi_key: str = ""  # eBay UK sold prices from compsapi.com; set in Settings -> Integrations
    apify_monthly_results: int = 1200
    apify_results_per_check: int = 5
    apify_min_buy_gbp: float = 10.0
    # Live eBay UK auctions out of the same Apify allowance (services/apify_auctions.py). Off until switched on in Settings, where
    # the results per day (20) and checks per day (2) are set too
    apify_auctions_enabled: bool = False
    apify_auction_actor: str = "topapi~ebay-listings-scraper"
    auctions_enabled: bool = True  # match, score and announce the auctions that come in by e-mail
    # Google searches made by the AI, billed one by one (user, 29 Dec: off). It still reads Scan photos, order e-mails and draw posts, for
    # next to nothing; what a thing sells for comes from eBay's sales alone. True = search again, inside the month's budget
    ai_web_search_enabled: bool = False
    late_sweep_enabled: bool = True  # 21:00-23:30 UTC expiring-quota sweep (strictly keeps 5-search buffer)
    deal_ai_enabled: bool = False  # channel posts are priced from eBay sales alone (user, 21 Dec); True = AI for the rest
    # eBay's robots.txt closes its search pages to robots, so they are left alone. True reads them again, through home
    ebay_page_reads: bool = False
    ebay_direct_fallback: bool = False  # try eBay from the VPS when home can't: eBay refuses datacenter IPs
    ebay_client_id: str = ""
    ebay_client_secret: str = ""
    # Specialist reference prices (free): BrickLink sold prices for LEGO (needs all four keys from a BrickLink
    # account, API page; register the VPS IP there), TCGdex/Cardmarket averages for Pokémon singles (no key)
    bricklink_consumer_key: str = ""
    bricklink_consumer_secret: str = ""
    bricklink_token: str = ""
    bricklink_token_secret: str = ""
    tcgdex_enabled: bool = False  # Cardmarket singles are mostly second-hand: off (brand-new stock only)
    eur_to_gbp: float = 0.86
    free_screen_min_buy_gbp: float = 10.0  # cheaper posts rarely clear the profit bar: don't spend a lookup on them
    # Free public deal feeds (HotUKDeals RSS), read hourly on the VPS with no AI: posts go through the same filters
    # Channels always watched and first for the AI budget (comma-separated names, emoji ignored)
    # (restock-oos-monitor was one until 23 Dec: 70 checks, no wins)
    priority_channels: str = ""
    # First day of the month with a fresh CompsAPI quota (upgraded late on 21 Dec; paid plans renew on the billing date)
    compsapi_renewal_day: int = 22
    # Paid eBay searches (services/search_guard.py). Fixed caps are "channel:searches an hour", comma-separated.
    # 0 = no paid search at all: restock-oos-monitor used 23 of 136 on 23 Dec and none of its 89 checks ever won.
    channel_search_caps: str = "70-90-discount:2,restock-oos-monitor:0,ps-direct-uk-online:0,ebay-tcg-new-listings:2"
    search_cap_other: int = 10  # any other channel that has not earned more, an hour
    search_cap_favoured: int = 40  # proven channels and hyped products: only there to stop a runaway burst
    search_reserve_share: float = 0.6  # of each day's searches, kept for proven channels and hyped products
    # The rest of the day's searches are let out hour by hour (services/compsapi.py). Proven channels never wait for the clock.
    search_head_start_hours: float = 2.0  # how far ahead of the clock the other channels may be
    search_keep_for_proven: float = 0.1  # of each day's searches, never used by any other channel
    # The resell lanes (services/lanes.py) are held tighter, on top of the caps above: "lane:searches an hour/a day". Proven channels are not,
    # nor is a Dyson, ghd, Shark, Oral-B or Ninja at 25% or more under the old price its post gives: that is searched for like any other post
    lane_search_caps: str = "warhammer:3/6,jellycat:3/5,popmart:3/5,beauty_tech:3/8,book:2/4,vinyl:2/3,fragrance:2/4,sneakers:3/7,streetwear:3/7"
    lane_search_cap_all: str = "6/24"  # all the lanes together, an hour/a day
    lane_search_set_aside: float = 0.06  # of a day's searches, kept for them out of the spare 40%, never out of the reserve
    # Nightly encrypted backups (app/backup): kept in data/backups and, once one of the two is set up, somewhere else too
    backup_enabled: bool = True
    backup_passphrase: str = ""  # empty: SESSION_SECRET is used. Either way a copy of .env is needed to restore elsewhere
    backup_hour_utc: int = 3
    backup_keep_daily: int = 7
    backup_keep_weekly: int = 4
    backup_keep_monthly: int = 6
    # S3-compatible storage (Cloudflare R2, Backblaze B2, AWS, MinIO)
    backup_s3_endpoint: str = ""  # https://<account>.r2.cloudflarestorage.com, https://s3.<region>.backblazeb2.com
    backup_s3_bucket: str = ""
    backup_s3_region: str = ""  # empty: read from the endpoint, else "auto"
    backup_s3_key_id: str = ""
    backup_s3_secret: str = ""
    backup_s3_prefix: str = "resell-intel/"
    # or a machine of your own over SSH: user@host:/folder
    backup_rsync_target: str = ""
    backup_rsync_port: int = 22
    # Held stock is priced again once a week, late in the day, out of what the live deals left over (services/holdings.py)
    holdings_refresh_enabled: bool = True
    holdings_refresh_days: int = 7
    holdings_refresh_from_hour: int = 21  # UTC; the day's searches renew at midnight
    holdings_searches_a_day: int = 10  # never more than this
    holdings_leave_spare: int = 3  # and never the last few that are not reserved
    holdings_admins_only: bool = True  # other accounts' stock is priced from the app's own deals, without paid searches
    search_keep_for_boxes: int = 8  # of each day's searches, the last few are only for new sealed hobby boxes
    default_min_roi_box_pct: float = 8.0  # minimum ROI for those boxes: a £315 box that sells for £410 makes £37, or 12%
    topps_launches_enabled: bool = True  # Topps UK's own public list of launch draws (services/topps_launches.py)
    # The drop calendar (services/drop_calendar.py): what goes on sale at a set time. No searches, no AI
    drop_superrare_enabled: bool = True  # Super Rare Games' numbered games: one small list an hour, and the pages of new ones
    drop_mattel_enabled: bool = True  # Mattel Creations UK: RLC, Skullector, Elite 64 and what is rationed per customer
    drop_research_enabled: bool = True  # the "drops" list in the release radar's research JSON (needs radar_feed_enabled)
    drop_topps_enabled: bool = True  # Topps UK's releases by the day and hour Discord posts give (services/topps_calendar.py)
    # A well-known make far under its old price is told, also without an eBay check when no search is left for it, and so is
    # what makes less than the profit bar when nothing limits it to one each (services/price_cuts.py)
    price_cut_alerts_per_day: int = 6  # 0 = off
    price_cut_min_off_pct: float = 70.0
    # Before such a cut is told, eBay is asked what it sells for (user, 29 Dec 2026). Out of the weaker channels' part of the day, also when the
    # clock has not let it out yet; never out of the reserve, and within each channel's own cap an hour
    price_cut_searches_per_day: int = 8
    deal_feeds_enabled: bool = True
    deal_feed_trending: bool = True  # also read the site-wide "trending" feed (community-voted deals)
    deal_feed_tags: str = (
        "lego,lego-star-wars,lego-technic,pokemon,magic-the-gathering,nintendo-switch,nintendo-switch-2,ps5,playstation,"
        "xbox-series-x,console,controller,steam-deck,vr-headset,gaming,funko-pop,toy,hot-wheels,barbie,playmobil,disney,"
        "star-wars,board-games,dyson,apple,apple-airpods,headphones,sonos,shark,ninja,oral-b,perfume,warhammer,vinyl"
    )
    deal_feed_interval_minutes: int = 60
    deal_feed_trending_minutes: int = 15  # the trending feed alone is read this often (minimum 10)
    discord_posts_enabled: bool = True  # the Discord channels the forwarder sends in
    # Watchlist entries the app adds by itself (services/auto_watch.py)
    auto_watch_enabled: bool = True
    auto_watch_days: int = 30  # without a fresh win, an entry removes itself after this long
    weekly_sweep_enabled: bool = True
    weekly_sweep_targets: int = 18  # products checked a week, one eBay search each
    # Retailers' own affiliate product files, Awin and the like (services/merchant_feeds.py). The addresses hold your key
    affiliate_feeds_enabled: bool = False
    affiliate_feed_urls: str = ""  # one or more, separated by a space
    affiliate_feed_hours: int = 12  # between two reads of the same file
    affiliate_feed_max_mb: int = 150  # of a packed file; a bigger one is not read
    # LEGO's own list of sets about to retire, read once a week (services/retiring_lego.py). No paid searches
    retiring_lego_enabled: bool = True
    long_term_holds_enabled: bool = False  # switched off at the owner's wish (1 Jan 2027); retiring_lego stays on for fast_pass.py
    retiring_lego_off_pct: float = 30.0  # the target price is this far under the UK retail price
    retiring_lego_min_rrp_gbp: float = 20.0  # below that, postage and fees eat what a retired set gains
    # New shops and the weekly release check are held tighter still, and never touch the reserve
    shop_search_cap: int = 5  # an hour, for each shop
    shop_search_cap_all: int = 10  # an hour, for all the unproven shops together
    shop_search_day_share: float = 0.2  # of a day's searches, for all of them together
    shop_search_set_aside: float = 0.1  # of a day's searches, kept for them out of the spare 40%
    # Shop watchers (services/shop_list.py): each shop's own public product list, read once an hour
    shop_watch_totalcards: bool = True
    shop_watch_titancards: bool = True
    shop_watch_doublesleeved: bool = True
    shop_watch_cardvault: bool = True
    shop_watch_ultimatetcg: bool = True
    shop_watch_gatheringgames: bool = True
    shop_watch_romulusgames: bool = True
    shop_watch_collectorsedge: bool = True
    shop_watch_tokyotoys: bool = True
    shop_watch_sportscardsdirect: bool = True
    shop_watch_sportstradingcardsuk: bool = True
    shop_watch_jakesbreaks: bool = True
    shop_watch_maniacards: bool = True
    shop_watch_pcommando: bool = True
    shop_watch_kaboomcards: bool = True
    shop_watch_completeyourcollection: bool = True
    shop_watch_toybarnhaus: bool = True
    shop_watch_bargainmax: bool = True
    shop_watch_jadlam: bool = True
    shop_watch_gamecollection: bool = True
    shop_watch_funstock: bool = True
    shop_watch_recordstore: bool = True
    shop_watch_assai: bool = True
    shop_watch_crashrecords: bool = True
    shop_watch_badworld: bool = True
    shop_watch_bloodrecords: bool = True
    shop_watch_magicmadhouse: bool = True
    shop_watch_interval_minutes: int = 60
    # Reddit through its official API only (services/reddit_feed.py). Off until you add your own free keys.
    # Look-only log of the sneaker channels; stops by itself after this UTC date ("" = off). What the app itself uses of them is in services/demand.py.
    sneaker_log_until: str = "2026-12-28"
    reddit_enabled: bool = False  # parked (user, 20 Dec): low signal next to Discord + HotUKDeals
    second_server: str = ""  # a Discord server whose posts are counted and compared (services/second_server.py); named on the Settings page
    second_server_live: bool = True  # forward deals from the second Discord server to the app while still comparing in the background
    second_server_stands_in: bool = True  # while the main server sends nothing, the second one's posts are read for deals like its own
    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    reddit_subreddits: str = "hotukdeals,UKDeals,GameDealsUK,legodeal,PokemonTCGDeals"
    reddit_interval_minutes: int = 30
    watchlist_enabled: bool = True
    price_drop_pct: float = 30.0  # a price this far under its own average (or the shop's was-price) is flagged
    free_screen_per_hour: int = 60  # free eBay-only checks on channels that haven't earned AI time (0 = off)
    unproven_budget_share: float = 0.6  # channels with no £30+ deal yet stop at this share of the released budget  # grounded search for active/sold counts when eBay won't answer

    # UK exit-platform fee defaults for the selling-route Payout Matrix
    default_ebay_business_fee_pct: float = 12.8
    default_ebay_business_order_fee_gbp: float = 0.30
    default_ebay_regulatory_fee_pct: float = 0.35
    default_stockx_fee_pct: float = 9.5
    default_stockx_processing_pct: float = 3.0
    default_stockx_shipping_gbp: float = 4.00

    # Shelf scanner upload cap
    scan_max_upload_mb: int = 8

    database_url: str = "sqlite:///./data/resell_intel.db"
    worker_concurrency: int = 6
    log_level: str = "INFO"

    @field_validator("gemini_extraction_model", "gemini_research_model")
    @classmethod
    def _studio_models_only(cls, value: str, info) -> str:
        value = (value or "").strip()
        default = DEFAULT_EXTRACTION_MODEL if info.field_name == "gemini_extraction_model" else DEFAULT_RESEARCH_MODEL
        if not value or "neon" in value.lower():  # gemini-4-neon is retired here: AI Studio Gemini models only
            if value:
                logging.getLogger("resell-intel.config").warning("Ignoring model %r for %s; using %s", value, info.field_name, default)
            return default
        return value

    # Back-compat names for code/templates written before the model split
    @property
    def gemini_model(self) -> str:
        return self.gemini_extraction_model

    @property
    def gemini_report_model(self) -> str:
        return self.gemini_research_model

    @property
    def normalized_base_url(self) -> str:
        return self.public_base_url.rstrip("/")

    @property
    def ntfy_subscribe_url(self) -> str:
        if not self.ntfy_topic:
            return ""
        return f"{self.ntfy_public_url.rstrip('/')}/{self.ntfy_topic.lstrip('/')}"

    @property
    def microsoft_configured(self) -> bool:
        return bool(self.ms_client_id and self.ms_client_secret and self.ms_redirect_uri)

    @property
    def firebase_configured(self) -> bool:
        return bool(self.firebase_service_account_path and Path(self.firebase_service_account_path).is_file())

    def read_version_info(self) -> dict[str, str]:
        path = Path(self.version_file_path)
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return {
                    "git_sha": str(data.get("git_sha") or self.app_git_sha)[:12],
                    "updated_at": str(data.get("updated_at") or "Live"),
                }
            except Exception:
                pass
        return {"git_sha": self.app_git_sha[:12], "updated_at": "Initial Deploy"}


@lru_cache
def get_settings() -> Settings:
    return Settings()

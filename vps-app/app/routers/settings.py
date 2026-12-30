"""Live runtime settings (/settings) & Mobile Notification Preferences (/alerts)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from datetime import datetime, timedelta, timezone

from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select, update

from app.auth import clear_session_cookie, get_current_user, login_redirect, request_is_https, set_session_cookie
from app.models import DeviceToken, OAuthMailAccount, RetailerDiscount, User
from app.routers.auctions import settings_panel
from app.routers.auth_routes import start_microsoft_flow
from app.security import TooBusy, check_password, hash_password_async, weak_password
from app.services import mail_queue, microsoft, mutes
from app.services.notifier import send_test_fcm, send_test_ntfy, topic_ok
from app.services.scarcity import artist_list
from app.services.sources import shops_paused, source_status
from app.services.stacking import examples_for
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["settings"])

ALERT_CATEGORY_CHOICES = [
    ("trading_cards", "🃏", "Sealed TCG", "Instant ping on sealed Pokémon & TCG (ETBs, booster boxes, collections)"),
    ("clothes", "🧥", "Clothes & Shoes", "Instant ping on brand-new streetwear, outerwear, designer and sneaker flips"),
    ("lego_toys", "🧱", "LEGO & Toys", "Instant ping on sealed LEGO sets & toys"),
    ("retail_tech", "🏷️", "Retail & Tech", "Instant ping on UK retailer discounts, electronics & clearance"),
]


def _render_settings(
    request: Request,
    *,
    template_name: str = "settings.html",
    active_nav: str = "settings",
    saved: bool = False,
    test_notify_status: str | None = None,
    test_fcm_message: str | None = None,
    test_fcm_ok: bool | None = None,
    update_message: str | None = None,
    error: str | None = None,
    account_message: str | None = None,
    link_check_message: str | None = None,
    status_code: int = 200,
):
    settings = request.app.state.settings
    user = get_current_user(request)
    session_factory = request.app.state.session_factory
    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings, user.id)
        device_count = db.execute(select(func.count(DeviceToken.id)).where(DeviceToken.user_id == user.id)).scalar_one()
        mail_account = db.execute(
            select(OAuthMailAccount).where(OAuthMailAccount.user_id == user.id, OAuthMailAccount.provider == "microsoft")
        ).scalar_one_or_none()
        global_settings = get_or_create_runtime_settings(db, settings)
        shop_discounts = list(db.execute(select(RetailerDiscount).where(RetailerDiscount.user_id == user.id)
                                         .order_by(func.lower(RetailerDiscount.shop))).scalars())
        muted = mutes.current(db, user.id)
        unread_mail = mail_queue.subjects(db, user.id)
        auction_panel = settings_panel(request, db, user) if template_name == "settings.html" else None
    ntfy_topic = runtime_settings.ntfy_topic or (settings.ntfy_topic if user.is_admin else "")
    ntfy_subscribe_url = f"{settings.ntfy_public_url.rstrip('/')}/{ntfy_topic.lstrip('/')}" if ntfy_topic else ""
    mail_status = request.query_params.get("mail", "")
    forwarding_verification = None
    if user.forwarding_verification and user.forwarding_verification_at:
        verified_at = user.forwarding_verification_at
        if verified_at.tzinfo is None:
            verified_at = verified_at.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - verified_at < timedelta(days=2):
            try:
                forwarding_verification = json.loads(user.forwarding_verification)
            except ValueError:
                forwarding_verification = None

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context={
            "runtime_settings": runtime_settings,
            "env_settings": settings,
            "device_count": device_count,
            "shop_discounts": shop_discounts,
            "discount_examples": examples_for([d.shop for d in shop_discounts]),
            "alert_category_choices": ALERT_CATEGORY_CHOICES,
            "auction_panel": auction_panel,
            "artists_saved": request.query_params.get("artists") == "saved",
            "auctions_saved": request.query_params.get("auctions", ""),
            "selected_alert_categories": runtime_settings.notify_category_set,
            "version_info": settings.read_version_info(),
            "saved": saved,
            "test_notify_status": test_notify_status,
            "test_fcm_message": test_fcm_message,
            "test_fcm_ok": test_fcm_ok,
            "update_message": update_message,
            "error": error,
            "active_nav": active_nav,
            "current_user": user,
            "mail_account": mail_account,
            "mail_status": mail_status,
            "forwarding_address": f"{user.forwarding_token}@{settings.forwarding_email_domain}",
            "forwarding_verification": forwarding_verification,
            "global_ignored_channels": global_settings.ignored_channels,
            "ntfy_topic": ntfy_topic,
            "ntfy_subscribe_url": ntfy_subscribe_url,
            "account_message": account_message,
            "link_check_message": link_check_message,
            "link_check_status": request.app.state.link_checker.status() if hasattr(request.app.state, "link_checker") else None,
            "forwarder_status": request.app.state.forwarder_monitor.status() if hasattr(request.app.state, "forwarder_monitor") else None,
            "ebay_fetch": {"online": request.app.state.remote_fetch.online, "reading": request.app.state.settings.ebay_page_reads, "stats": request.app.state.remote_fetch.stats()} if hasattr(request.app.state, "remote_fetch") else None,
            "bulk_reanalyze": getattr(request.app.state, "bulk_reanalyze", None),
            "comps_searches": request.app.state.comps_api.status() if user.is_admin and hasattr(request.app.state, "comps_api") else None,
            "search_guard": request.app.state.search_guard.status() if user.is_admin and hasattr(request.app.state, "search_guard") else None,
            "source_groups": source_status(settings, getattr(request.app.state, "search_guard", None), shops_paused(request.app.state)) if user.is_admin else [],
            "sources_saved": request.query_params.get("sources") == "saved",
            "ai_budget": request.app.state.ai_budget.status() if hasattr(request.app.state, "ai_budget") else None,
            "channel_top": request.app.state.worker_pool.channels.top(20) if user.is_admin else [],
            "channel_busiest": request.app.state.worker_pool.channels.busiest(10) if user.is_admin else [],
            "channel_catalogue": request.app.state.channel_picker.catalogue() if user.is_admin and hasattr(request.app.state, "channel_picker") else [],
            "channel_scorecard": request.app.state.channel_picker.scorecard() if user.is_admin and hasattr(request.app.state, "channel_picker") else [],
            "channel_busy_skipped": request.app.state.channel_picker.busiest_skipped(
                {k: c["received"] for k, c in request.app.state.worker_pool.channels.counts.items()}
            ) if user.is_admin and hasattr(request.app.state, "channel_picker") else [],
            "channel_auto_select": settings.channel_auto_select,
            "muted": muted,
            "unread_mail": unread_mail,
            "backup": request.app.state.backups.status() if user.is_admin else None,
        },
        status_code=status_code,
    )


@router.get("/alerts", response_class=HTMLResponse)
async def alerts_page(request: Request):
    settings = request.app.state.settings
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    return _render_settings(request, template_name="alerts.html", active_nav="alerts")


@router.post("/alerts", response_class=HTMLResponse)
async def alerts_update(request: Request):
    settings = request.app.state.settings
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)

    form = await request.form()
    notify_high_roi = form.get("notify_high_roi") in ("1", "true", "on", "yes")
    valid_keys = {k for k, _, _, _ in ALERT_CATEGORY_CHOICES}
    selected = [str(v).strip().lower() for v in form.getlist("notify_categories") if str(v).strip().lower() in valid_keys]

    session_factory = request.app.state.session_factory
    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings, user.id)
        runtime_settings.notify_high_roi = notify_high_roi
        runtime_settings.notify_categories = ",".join(sorted(set(selected)))
        tier_val = str(form.get("notify_min_tier") or "watchlist").strip().lower()
        runtime_settings.notify_min_tier = tier_val if tier_val in ("watchlist", "high", "sniper") else "watchlist"
        runtime_settings.notify_fast_sellers_only = form.get("notify_fast_sellers_only") in ("1", "true", "on", "yes")
        if "sniper_min_profit_gbp" in form:
            try:
                runtime_settings.sniper_min_profit_gbp = max(0.0, min(5000.0, round(float(form.get("sniper_min_profit_gbp") or 30.0), 2)))
            except ValueError:
                pass
        if "sniper_min_roi_pct" in form:
            try:
                runtime_settings.sniper_min_roi_pct = max(0.0, min(1000.0, round(float(form.get("sniper_min_roi_pct") or 35.0), 1)))
            except ValueError:
                pass
        if "sniper_min_sold_30d" in form:
            try:
                runtime_settings.sniper_min_sold_30d = max(1, min(200, int(form.get("sniper_min_sold_30d") or 10)))
            except ValueError:
                pass
            runtime_settings.sniper_require_high_confidence = form.get("sniper_require_high_confidence") in ("1", "true", "on", "yes")
        db.commit()

    return _render_settings(request, template_name="alerts.html", active_nav="alerts", saved=True)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    settings = request.app.state.settings
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    comps_api = getattr(request.app.state, "comps_api", None)
    if user.is_admin and comps_api is not None and comps_api.enabled:
        with contextlib.suppress(asyncio.TimeoutError):  # free call; without an answer the last known figure is shown
            await asyncio.wait_for(comps_api.refresh_quota(), 3)
    return _render_settings(request)


@router.post("/settings", response_class=HTMLResponse)
async def settings_update(
    request: Request,
    min_roi_pct: float = Form(...),
    min_net_profit_gbp: float = Form(...),
    platform_fee_pct: float = Form(...),
    default_shipping_gbp: float = Form(...),
    ignored_channels: str | None = Form(default=None),
    ntfy_topic: str | None = Form(default=None),
    ebay_business_fee_pct: float | None = Form(default=None),
    ebay_business_order_fee_gbp: float | None = Form(default=None),
    ebay_regulatory_fee_pct: float | None = Form(default=None),
    stockx_fee_pct: float | None = Form(default=None),
    stockx_processing_pct: float | None = Form(default=None),
    stockx_shipping_gbp: float | None = Form(default=None),
    default_cashback_pct: float | None = Form(default=None),
    packaging_gbp: float | None = Form(default=None),
    min_roi_box_pct: float | None = Form(default=None),
):
    settings = request.app.state.settings
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)

    fee_values = [v for v in (ebay_business_fee_pct, ebay_regulatory_fee_pct, stockx_fee_pct, stockx_processing_pct, default_cashback_pct) if v is not None]
    gbp_values = [v for v in (ebay_business_order_fee_gbp, stockx_shipping_gbp, packaging_gbp) if v is not None]
    error_msg: str | None = None
    if (
        min_roi_pct < 0 or min_net_profit_gbp < 0 or platform_fee_pct < 0 or platform_fee_pct > 50 or default_shipping_gbp < 0
        or any(v < 0 or v > 50 for v in fee_values) or any(v < 0 for v in gbp_values) or (min_roi_box_pct or 0) < 0
    ):
        error_msg = "Please enter valid non-negative numbers (fee % must be between 0 and 50)."

    topic = (ntfy_topic or "").strip().strip("/")
    if not error_msg and topic and not topic_ok(topic):
        error_msg = "The ntfy topic can only have letters, numbers, - and _ (64 at most), without the address in front."

    if not error_msg:
        session_factory = request.app.state.session_factory
        with session_factory() as db:
            runtime_settings = get_or_create_runtime_settings(db, settings, user.id)
            runtime_settings.min_roi_pct = round(min_roi_pct, 1)
            runtime_settings.min_net_profit_gbp = round(min_net_profit_gbp, 2)
            runtime_settings.platform_fee_pct = round(platform_fee_pct, 2)
            runtime_settings.default_shipping_gbp = round(default_shipping_gbp, 2)
            for field, value in (
                ("ebay_business_fee_pct", ebay_business_fee_pct),
                ("ebay_business_order_fee_gbp", ebay_business_order_fee_gbp),
                ("ebay_regulatory_fee_pct", ebay_regulatory_fee_pct),
                ("stockx_fee_pct", stockx_fee_pct),
                ("stockx_processing_pct", stockx_processing_pct),
                ("stockx_shipping_gbp", stockx_shipping_gbp),
                ("default_cashback_pct", default_cashback_pct),
                ("packaging_gbp", packaging_gbp),
                ("min_roi_box_pct", min_roi_box_pct),
            ):
                if value is not None:
                    setattr(runtime_settings, field, round(value, 2))
            if ntfy_topic is not None:
                runtime_settings.ntfy_topic = topic
            # Ignored channels filter the SHARED Discord feed, so only the admin may change them
            if ignored_channels is not None and user.is_admin:
                runtime_settings.ignored_channels = ", ".join(
                    ch.strip().lower().lstrip("#") for ch in ignored_channels.split(",") if ch.strip()
                )
            db.commit()
        request.app.state.discounts.forget()  # the "every other shop" rate is one of these

    return _render_settings(
        request,
        saved=error_msg is None,
        error=error_msg,
        status_code=200 if error_msg is None else 400,
    )


@router.post("/settings/artists")
def save_artists(request: Request, vinyl_artists: str = Form(default="", max_length=6000)):
    """The A-List: whose records are told about also when anybody can order one (services/vinyl_drops.py)."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, back="/settings")
    with request.app.state.session_factory() as db:
        get_or_create_runtime_settings(db, request.app.state.settings, user.id).vinyl_artists = "\n".join(artist_list(vinyl_artists))
        db.commit()
    return RedirectResponse("/settings?artists=saved#artists", status_code=303)


@router.post("/settings/order-emails/done")
async def order_emails_done(request: Request, ids: str = Form("", max_length=20_000), back: str = Form("", max_length=20)):
    """The orders whose e-mail could not be read have been logged by hand, or their prices looked at: take away the ones the page showed."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        mail_queue.forget_given_up(db, user.id, [int(i) for i in ids.split(",") if i.isascii() and i.isdigit() and len(i) < 16])
    return RedirectResponse(url=back if back in ("/ledger", "/holdings") else "/settings#mail", status_code=303)


@router.post("/settings/backup")
async def backup_now(request: Request):
    """Make a backup now. The answer is on the Settings page: it can take a while."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Only the admin can do this.")
    backups = request.app.state.backups
    if backups.enabled and not backups.running:
        request.app.state.backup_task = asyncio.create_task(backups.run_once(), name="backup-now")
        await asyncio.wait({request.app.state.backup_task}, timeout=8)
    return RedirectResponse("/settings#backups", status_code=303)


@router.post("/settings/password", response_class=HTMLResponse)
async def settings_change_password(
    request: Request,
    current_password: str = Form(default=""),
    new_password: str = Form(...),
):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)

    def answer(words: str, status_code: int = 400):
        return _render_settings(request, account_message=words, status_code=status_code)

    if weak := weak_password(new_password, user.email):
        return answer(weak)
    wrong, key = request.app.state.sign_in_guard.wrong, ("user", user.id)
    if wrong.wait(key):
        return answer("Too many wrong passwords. Please try again in 15 minutes.", 429)
    try:
        if user.password_hash:
            wrong.add(key)
            if not await check_password(current_password, user.password_hash):
                return answer("Current password is incorrect.")
            wrong.undo(key)
        hashed = await hash_password_async(new_password)
    except TooBusy:
        return answer("The app is busy. Please try again in a minute.", 503)
    epoch = _end_sessions(request, user, password_hash=hashed)
    response = answer("Password updated. Every other phone and browser was signed out.", 200)
    set_session_cookie(response, request.app.state.settings.session_secret, user.id, secure=request_is_https(request), epoch=epoch)
    return response


def _end_sessions(request: Request, user: User, **also) -> int:
    """Every session of this account ends, this one too unless it is given a new cookie. Returns the new round's number."""
    with request.app.state.session_factory() as db:
        db.execute(update(User).where(User.id == user.id).values(session_epoch=User.session_epoch + 1, **also))
        db.commit()
        return db.execute(select(User.session_epoch).where(User.id == user.id)).scalar_one()


@router.post("/settings/sign-out-everywhere")
async def sign_out_everywhere(request: Request):
    """For a lost phone: a copied or forgotten session is worth nothing from now on."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    _end_sessions(request, user)
    response = RedirectResponse("/login", status_code=303)
    clear_session_cookie(response)
    return response


@router.post("/settings/microsoft/link")
async def link_microsoft(request: Request):
    """Sign in with Microsoft from now on. Only from inside the account: an address alone proves nothing."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not request.app.state.settings.microsoft_configured:
        return RedirectResponse("/settings#account", status_code=303)
    return start_microsoft_flow(request, mode="link", scopes=microsoft.SIGNIN_SCOPES, user_id=user.id, next_url="/settings")


@router.post("/settings/test-notify", response_class=HTMLResponse)
async def settings_test_notify(request: Request, source: str = Form(default="settings")):
    settings = request.app.state.settings
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)

    with request.app.state.session_factory() as db:
        topic = get_or_create_runtime_settings(db, settings, user.id).ntfy_topic
    ok = await send_test_ntfy(settings, topic=topic or (settings.ntfy_topic if user.is_admin else ""))
    if source == "alerts":
        return _render_settings(request, template_name="alerts.html", active_nav="alerts", test_notify_status="sent" if ok else "failed")
    return _render_settings(request, test_notify_status="sent" if ok else "failed")


@router.post("/settings/test-fcm", response_class=HTMLResponse)
async def settings_test_fcm(request: Request, source: str = Form(default="settings")):
    settings = request.app.state.settings
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)

    ok, message = await send_test_fcm(settings, request.app.state.session_factory, user_id=user.id)
    if source == "alerts":
        return _render_settings(request, template_name="alerts.html", active_nav="alerts", test_fcm_ok=ok, test_fcm_message=message)
    return _render_settings(request, test_fcm_ok=ok, test_fcm_message=message)


def _request_update(settings) -> str | None:
    """Drop the trigger file the systemd .path unit watches; returns an error message or None."""
    trigger_path = Path(settings.update_trigger_path)
    try:
        trigger_path.parent.mkdir(parents=True, exist_ok=True)
        trigger_path.write_text(datetime.now(timezone.utc).isoformat() + "\n", encoding="utf-8")
    except OSError as exc:
        return str(exc)
    return None


_last_deploy_ping = {"at": 0.0}
DEPLOY_PING_MIN_SECONDS = 20.0


@router.post("/api/deploy/check", status_code=202)
async def deploy_check(request: Request) -> dict:
    """Instant deploy: a push to main pings this (GitHub Actions), so the VPS updater runs now, not in ≤5 min.

    Unauthenticated on purpose: it can only make the updater fetch origin/main and rebuild if there are new
    commits (a no-op otherwise), and it is throttled to one trigger per 20 s.
    """
    now = time.monotonic()
    if now - _last_deploy_ping["at"] < DEPLOY_PING_MIN_SECONDS:
        return {"status": "throttled"}
    _last_deploy_ping["at"] = now
    error = _request_update(request.app.state.settings)
    return {"status": "error", "detail": error} if error else {"status": "triggered"}


@router.post("/settings/check-update", response_class=HTMLResponse)
async def settings_check_update(request: Request):
    settings = request.app.state.settings
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not user.is_admin:
        return _render_settings(request, update_message="Only the admin can trigger server updates.", status_code=403)

    error = _request_update(settings)
    msg = (
        f"Could not write update trigger file: {error}" if error else
        "Update check triggered! The VPS auto-updater will pull any new commits from origin/main and rebuild cleanly if an update is available."
    )

    return _render_settings(request, update_message=msg)


def describe_link_counts(counts: dict[str, int]) -> str:
    if not counts.get("checked"):
        return "No buy links were due for a check."
    parts = [f"{counts.get(k, 0)} {k}" for k in ("live", "sold", "expired", "unknown") if counts.get(k)]
    extra = []
    if counts.get("hidden"):
        extra.append(f"{counts['hidden']} hidden from the feed")
    if counts.get("restored"):
        extra.append(f"{counts['restored']} back in stock")
    text = f"Checked {counts['checked']}: " + ", ".join(parts or ["no result"])
    return text + (f" ({'; '.join(extra)})" if extra else "") + "."


@router.post("/admin/link-check", response_class=HTMLResponse)
async def admin_link_check(request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not user.is_admin:
        return _render_settings(request, link_check_message="Only the admin can run the link check.", status_code=403)
    counts = await request.app.state.link_checker.run_once()
    return _render_settings(request, link_check_message=describe_link_counts(counts))


@router.post("/admin/channels/{channel_id}", response_class=HTMLResponse)
async def admin_channel_override(request: Request, channel_id: str, mode: str = Form("")):
    """Force a Discord channel to be watched or skipped ("" = back to automatic)."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not user.is_admin:
        return _render_settings(request, error="Only the admin can change watched channels.", status_code=403)
    request.app.state.channel_picker.set_override(channel_id[:32], mode)
    return _render_settings(request, account_message="Channel updated.")


BULK_REANALYZE_LIMIT = 30


def _ai_estimate_deal_ids(session_factory, limit: int = BULK_REANALYZE_LIMIT) -> list[str]:
    """Recent shared deals whose sold price isn't backed by real sales (stored or derived for older deals)."""
    from datetime import datetime, timedelta, timezone

    from app.models import Deal
    from app.services.price_basis import VERIFIED, price_basis

    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    with session_factory() as db:
        rows = db.execute(
            select(Deal).where(Deal.owner_user_id.is_(None), Deal.ingested_at >= cutoff, Deal.price_basis != VERIFIED)
            .order_by(Deal.ingested_at.desc()).limit(limit * 3)
        ).scalars().all()
        return [d.id for d in rows if (d.raw_text or d.buy_url) and price_basis(d)["basis"] != VERIFIED][:limit]


@router.post("/admin/reanalyze-ai", response_class=HTMLResponse)
async def admin_reanalyze_ai(request: Request):
    """Re-run research, one at a time, on recent deals still priced by AI (now that eBay goes via home)."""
    import asyncio

    from app.services.price_basis import VERIFIED
    from app.services.worker import reanalyze_deal

    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not user.is_admin:
        return _render_settings(request, link_check_message="Only the admin can do that.", status_code=403)
    state = getattr(request.app.state, "bulk_reanalyze", None)
    if state and state.get("running"):
        return _render_settings(request)

    ids = _ai_estimate_deal_ids(request.app.state.session_factory)
    state = {"running": bool(ids), "total": len(ids), "done": 0, "now_verified": 0}
    request.app.state.bulk_reanalyze = state

    async def _run() -> None:
        from app.models import Deal

        for deal_id in ids:
            try:
                await reanalyze_deal(request.app.state.research_engine, request.app.state.session_factory,
                                     request.app.state.settings, deal_id)
                with request.app.state.session_factory() as db:
                    deal = db.get(Deal, deal_id)
                    if deal is not None and deal.price_basis == VERIFIED:
                        state["now_verified"] += 1
            except Exception:  # keep going; one bad listing shouldn't stop the batch
                pass
            state["done"] += 1
        state["running"] = False

    if ids:
        state["task"] = asyncio.create_task(_run())
    return _render_settings(request)

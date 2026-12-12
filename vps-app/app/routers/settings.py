"""Live runtime settings (/settings) & Mobile Notification Preferences (/alerts)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select

from app.auth import is_authenticated, login_redirect
from app.models import DeviceToken
from app.services.notifier import send_test_fcm, send_test_ntfy
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["settings"])

ALERT_CATEGORY_CHOICES = [
    ("trading_cards", "🃏", "Trading Cards", "Instant ping on new Pokemon, TCG singles, sealed & bulk drops"),
    ("clothes", "🧥", "Clothes & Fashion", "Instant ping on outerwear, designer & vintage clothing flips"),
    ("lego_toys", "🧱", "LEGO & Toys", "Instant ping on sealed/unsealed LEGO sets, minifigs & toys"),
    ("vinted", "♻️", "Vinted Flips", "Instant ping on any new Vinted UK sourcing listing"),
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
    status_code: int = 200,
):
    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings)
        device_count = db.execute(select(func.count(DeviceToken.id))).scalar_one()

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context={
            "runtime_settings": runtime_settings,
            "env_settings": settings,
            "device_count": device_count,
            "alert_category_choices": ALERT_CATEGORY_CHOICES,
            "selected_alert_categories": runtime_settings.notify_category_set,
            "version_info": settings.read_version_info(),
            "saved": saved,
            "test_notify_status": test_notify_status,
            "test_fcm_message": test_fcm_message,
            "test_fcm_ok": test_fcm_ok,
            "update_message": update_message,
            "error": error,
            "active_nav": active_nav,
        },
        status_code=status_code,
    )


@router.get("/alerts", response_class=HTMLResponse)
async def alerts_page(request: Request):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)
    return _render_settings(request, template_name="alerts.html", active_nav="alerts")


@router.post("/alerts", response_class=HTMLResponse)
async def alerts_update(request: Request):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    form = await request.form()
    notify_high_roi = form.get("notify_high_roi") in ("1", "true", "on", "yes")
    valid_keys = {k for k, _, _, _ in ALERT_CATEGORY_CHOICES}
    selected = [str(v).strip().lower() for v in form.getlist("notify_categories") if str(v).strip().lower() in valid_keys]

    session_factory = request.app.state.session_factory
    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings)
        runtime_settings.notify_high_roi = notify_high_roi
        runtime_settings.notify_categories = ",".join(sorted(set(selected)))
        db.commit()

    return _render_settings(request, template_name="alerts.html", active_nav="alerts", saved=True)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)
    return _render_settings(request)


@router.post("/settings", response_class=HTMLResponse)
async def settings_update(
    request: Request,
    min_roi_pct: float = Form(...),
    min_net_profit_gbp: float = Form(...),
    platform_fee_pct: float = Form(...),
    default_shipping_gbp: float = Form(...),
    ignored_channels: str = Form(default=""),
):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    error_msg: str | None = None
    if min_roi_pct < 0 or min_net_profit_gbp < 0 or platform_fee_pct < 0 or platform_fee_pct > 50 or default_shipping_gbp < 0:
        error_msg = "Please enter valid non-negative numbers (fee % must be between 0 and 50)."

    if not error_msg:
        session_factory = request.app.state.session_factory
        with session_factory() as db:
            runtime_settings = get_or_create_runtime_settings(db, settings)
            runtime_settings.min_roi_pct = round(min_roi_pct, 1)
            runtime_settings.min_net_profit_gbp = round(min_net_profit_gbp, 2)
            runtime_settings.platform_fee_pct = round(platform_fee_pct, 2)
            runtime_settings.default_shipping_gbp = round(default_shipping_gbp, 2)
            cleaned_channels = ", ".join(
                ch.strip().lower().lstrip("#")
                for ch in ignored_channels.split(",")
                if ch.strip()
            )
            runtime_settings.ignored_channels = cleaned_channels
            db.commit()

    return _render_settings(
        request,
        saved=error_msg is None,
        error=error_msg,
        status_code=200 if error_msg is None else 400,
    )


@router.post("/settings/test-notify", response_class=HTMLResponse)
async def settings_test_notify(request: Request, source: str = Form(default="settings")):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    ok = await send_test_ntfy(settings)
    if source == "alerts":
        return _render_settings(request, template_name="alerts.html", active_nav="alerts", test_notify_status="sent" if ok else "failed")
    return _render_settings(request, test_notify_status="sent" if ok else "failed")


@router.post("/settings/test-fcm", response_class=HTMLResponse)
async def settings_test_fcm(request: Request, source: str = Form(default="settings")):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    ok, message = await send_test_fcm(settings, request.app.state.session_factory)
    if source == "alerts":
        return _render_settings(request, template_name="alerts.html", active_nav="alerts", test_fcm_ok=ok, test_fcm_message=message)
    return _render_settings(request, test_fcm_ok=ok, test_fcm_message=message)


@router.post("/settings/check-update", response_class=HTMLResponse)
async def settings_check_update(request: Request):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    trigger_path = Path(settings.update_trigger_path)
    try:
        trigger_path.parent.mkdir(parents=True, exist_ok=True)
        trigger_path.write_text(datetime.now(timezone.utc).isoformat() + "\n", encoding="utf-8")
        msg = "Update check triggered! The VPS auto-updater will pull any new commits from origin/main and rebuild cleanly if an update is available."
    except OSError as exc:
        msg = f"Could not write update trigger file: {exc}"

    return _render_settings(request, update_message=msg)

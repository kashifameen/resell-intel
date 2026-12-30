"""Admin-only Integrations page: set Gemini / Microsoft OAuth keys from the site, encrypted at rest."""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import get_current_user, login_redirect
from app.services.integrations import (
    FIELD_KEYS,
    apply_overrides,
    integration_status,
    load_overrides,
    save_integrations,
)

from app.services.sources import FIRST_SOURCES, KEYS as SOURCE_KEYS, save_switches, shops_paused, source_status

logger = logging.getLogger("resell-intel.integrations")
LONDON = ZoneInfo("Europe/London")
router = APIRouter(tags=["integrations"])


def _admin_or_redirect(request: Request):
    user = get_current_user(request)
    if user is None:
        return None, login_redirect(request)
    if not user.is_admin:
        return None, RedirectResponse(url="/settings", status_code=303)
    return user, None


async def reload_integrations(request: Request, changed: list[str]) -> None:
    """Push new values onto the live Settings and refresh whatever depends on them (no restart needed)."""
    state = request.app.state
    apply_overrides(state.session_factory, state.settings, state.env_integration_defaults)
    if "gemini_api_key" in changed:
        for holder in (state.research_engine, state.order_extractor):
            if hasattr(holder, "_client"):
                holder._client = None  # rebuilt lazily with the new key
    if "compsapi_key" in changed:
        state.comps_api.start_trial()
    if {"ms_client_id", "ms_client_secret", "ms_redirect_uri"} & set(changed):
        await state.mail_scheduler.start()  # no-op unless now configured and not already running


def _render(request: Request, user, *, message: str = "", status_code: int = 200) -> HTMLResponse:
    state = request.app.state
    overrides = load_overrides(state.session_factory, state.settings)
    return state.templates.TemplateResponse(
        request=request,
        name="integrations.html",
        context={
            "current_user": user,
            "active_nav": "settings",
            "fields": integration_status(state.settings, overrides, state.env_integration_defaults),
            "source_groups": source_status(state.settings, getattr(state, "search_guard", None), shops_paused(state)),
            "message": message,
            "microsoft_configured": state.settings.microsoft_configured,
            "public_base_url": state.settings.public_base_url.rstrip("/"),
            "forwarding_domain": state.settings.forwarding_email_domain,
            "smtp_listening": getattr(state, "smtp_server", None) is not None and state.smtp_server.port is not None,
        },
        status_code=status_code,
    )


@router.get("/settings/integrations", response_class=HTMLResponse)
async def integrations_page(request: Request):
    user, redirect = _admin_or_redirect(request)
    if redirect is not None:
        return redirect
    return _render(request, user)


@router.get("/settings/second-server", response_class=HTMLResponse)
def second_server_page(request: Request, note: str = ""):
    """Is the second Discord server worth its money? (services/second_server.py)"""
    user, redirect = _admin_or_redirect(request)
    if redirect is not None:
        return redirect
    state = request.app.state
    report, main_gone = state.server_compare.report(), state.server_compare.on and state.forwarder_monitor.main_is_gone()
    return state.templates.TemplateResponse(request=request, name="second_server.html", context={
        "current_user": user, "active_nav": "settings", "name": state.server_compare.wanted, "report": report,
        "starts": f"{datetime.fromisoformat(report['since']).astimezone(LONDON):%-d %b, %H:%M}" if report["since"] else "",
        "reader": state.forwarder_monitor.status().get("second") or {},
        "main_gone": main_gone, "stands_in": main_gone and state.settings.second_server_stands_in,
        "sample_note": (note or "")[:300]})


@router.post("/settings/second-server/sample-check")
async def second_server_sample_check(request: Request):
    """Admin-triggered capped eBay UK check on up to 10 unique second-server offers per click (max 20/day, spare searches only)."""
    from urllib.parse import quote
    from app.services.second_server import SAMPLE_BATCH

    user, redirect = _admin_or_redirect(request)
    if redirect is not None:
        return redirect
    state = request.app.state
    res = await state.server_compare.sample_unique_on_ebay(comps_api=getattr(state, "comps_api", None), limit=SAMPLE_BATCH)
    return RedirectResponse(url=f"/settings/second-server?note={quote(res.get('note', ''), safe='')}", status_code=303)


@router.post("/settings/second-server/ai-rank")
async def second_server_ai_rank(request: Request):
    """Admin-triggered near-free Gemini Flash-Lite pre-ranking of up to 20 unique second-server offers (no web search)."""
    from urllib.parse import quote

    user, redirect = _admin_or_redirect(request)
    if redirect is not None:
        return redirect
    state = request.app.state
    res = await state.server_compare.ai_rank_unique(ai_budget=getattr(state, "ai_budget", None))
    return RedirectResponse(url=f"/settings/second-server?note={quote(res.get('note', ''), safe='')}", status_code=303)


@router.post("/settings/integrations", response_class=HTMLResponse)
async def integrations_save(request: Request):
    user, redirect = _admin_or_redirect(request)
    if redirect is not None:
        return redirect
    form = await request.form()
    updates = {key: str(form.get(key, "") or "") for key in FIELD_KEYS}
    clear = {key for key in FIELD_KEYS if form.get(f"clear_{key}")}
    changed = save_integrations(request.app.state.session_factory, request.app.state.settings, updates, clear)
    await reload_integrations(request, changed)
    logger.info("Admin %s updated integrations: %s", user.id, ", ".join(changed) or "nothing")
    message = f"Saved: {', '.join(changed)}." if changed else "Nothing changed (blank fields keep their current value)."
    if "compsapi_key" in changed and request.app.state.settings.compsapi_key:
        message += " Testing CompsAPI on six products now; this takes about a minute."
    return _render(request, user, message=message)


@router.post("/settings/sources", response_class=HTMLResponse)
async def sources_save(request: Request):
    """Turn deal sources and alert channels on or off (admin). Applies at once, no restart."""
    user, redirect = _admin_or_redirect(request)
    if redirect is not None:
        return redirect
    form = await request.form()
    # a page opened before an update must not switch off what it never showed; the oldest ones do not say what they showed
    shown = set(form.getlist("shown")) or FIRST_SOURCES
    wanted = {key: form.get(key) in ("1", "on", "true", "yes") for key in SOURCE_KEYS & shown}
    changed = save_switches(request.app.state.session_factory, request.app.state.settings, wanted)
    logger.info("Admin %s changed sources: %s", user.id, ", ".join(changed) or "nothing")
    if form.get("back") == "settings":
        return RedirectResponse(url="/settings?sources=saved#sources", status_code=303)
    return _render(request, user, message=f"Sources updated: {', '.join(changed)}." if changed else "No source changed.")

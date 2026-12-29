"""Mobile Shelf Scanner: GET /scan (camera page) and POST /api/scan (vision -> UK comps -> Payout Matrix -> report)."""

from __future__ import annotations

import logging
from urllib.parse import quote_plus

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.auth import get_current_user, login_redirect
from app.services.ai_budget import NoSalesFound
from app.services.worker import build_deal_from_analysis, get_or_create_runtime_settings, snapshot_settings

logger = logging.getLogger("resell-intel.scan")

router = APIRouter(tags=["scan"])

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}


@router.get("/scan", response_class=HTMLResponse)
async def scan_page(request: Request, error: str = ""):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="scan.html",
        context={"current_user": user, "active_nav": "scan", "error": error or None,
                 "max_mb": request.app.state.settings.scan_max_upload_mb},
    )


@router.post("/api/scan")
async def scan_shelf_photo(request: Request, image: UploadFile = File(...)):
    user = get_current_user(request)
    wants_json = "application/json" in (request.headers.get("accept") or "")
    if user is None:
        if wants_json:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
        return login_redirect(request)

    settings = request.app.state.settings
    mime = (image.content_type or "image/jpeg").lower()
    if mime not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(status_code=415, detail="Please upload a JPEG, PNG, WEBP or HEIC photo.")
    max_bytes = settings.scan_max_upload_mb * 1024 * 1024
    data = await image.read(max_bytes + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Empty image upload.")
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image exceeds {settings.scan_max_upload_mb} MB.")

    pace = request.app.state.scan_pace
    own, together = pace[bool(user.is_admin)], pace["members"]
    if own.wait(user.id) or (not user.is_admin and together.wait("all")):  # a photo can use a paid search and AI money
        msg = f"That was the last photo for today: {own.limit} a day can be priced."
        if wants_json:
            return JSONResponse({"status": "limit", "detail": msg}, status_code=429)
        return RedirectResponse(url=f"/scan?error={msg.replace(' ', '+')}", status_code=303)
    own.add(user.id)
    if not user.is_admin:
        together.add("all")

    with request.app.state.session_factory() as db:
        runtime = snapshot_settings(get_or_create_runtime_settings(db, settings, user.id))

    msg = "Couldn't identify a priced product in that photo. Try a closer shot of the shelf label."
    try:
        analysis = await request.app.state.research_engine.analyze_image(data, mime, runtime)
    except NoSalesFound as exc:
        analysis, msg = None, f"That looks like {exc.title[:120]}, but {exc.why}."
    except Exception as exc:
        logger.warning("Shelf scan failed for user %s: %s", user.id, exc)
        analysis = None
    if analysis is None:
        if wants_json:
            return JSONResponse({"status": "not_found", "detail": msg}, status_code=422)
        return RedirectResponse(url=f"/scan?error={quote_plus(msg)}", status_code=303)

    deal = build_deal_from_analysis(
        analysis,
        lead_meta={"guild_name": "Shelf Scanner", "channel_name": "scan", "channel_id": "", "raw_text": "📷 In-store shelf scan"},
        owner_user_id=user.id,
    )
    with request.app.state.session_factory() as db:
        db.add(deal)
        db.commit()
        deal_id = deal.id

    logger.info("Shelf scan by user %s -> deal %s (%s)", user.id, deal_id, deal.title[:50])
    if wants_json:
        return {"status": "ok", "report_id": deal_id, "report_url": f"/reports/{deal_id}"}
    return RedirectResponse(url=f"/reports/{deal_id}", status_code=303)

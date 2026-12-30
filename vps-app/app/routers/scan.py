"""Mobile Shelf Scanner: GET /scan (camera page) and POST /api/scan (vision -> UK comps -> Payout Matrix -> report)."""

from __future__ import annotations

import logging
from urllib.parse import quote_plus

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.auth import get_current_user, login_redirect
from app.services.ai_budget import NoSalesFound
from app.services.price_check import analyze_text_check, build_verdict, parse_quick_input
from app.services.worker import build_deal_from_analysis, get_or_create_runtime_settings, snapshot_settings

logger = logging.getLogger("resell-intel.scan")

router = APIRouter(tags=["scan"])

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}


@router.get("/check")
async def quick_check_redirect():
    return RedirectResponse(url="/scan", status_code=302)


@router.get("/scan", response_class=HTMLResponse)
async def scan_page(request: Request, error: str = ""):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="scan.html",
        context={
            "current_user": user,
            "active_nav": "scan",
            "error": error or None,
            "check_result": None,
            "check_error": None,
            "max_mb": request.app.state.settings.scan_max_upload_mb,
        },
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


def _render_check_response(
    request: Request,
    user,
    *,
    result: dict | None = None,
    check_error: str | None = None,
    query: str = "",
    price_text: str = "",
    source: str = "retail",
    status_code: int = 200,
):
    is_htmx = (request.headers.get("hx-request") or "").lower() == "true"
    ctx = {
        "current_user": user,
        "active_nav": "scan",
        "error": None,
        "check_result": result,
        "check_error": check_error,
        "check_query": query,
        "check_price": price_text,
        "check_source": source,
        "ebay_fallback_url": f"https://www.ebay.co.uk/sch/i.html?_nkw={quote_plus(query)}&LH_Sold=1&LH_Complete=1" if query else "",
        "max_mb": request.app.state.settings.scan_max_upload_mb,
    }
    template = "partials/price_check_result.html" if is_htmx else "scan.html"
    return request.app.state.templates.TemplateResponse(
        request=request,
        name=template,
        context=ctx,
        status_code=status_code,
    )


@router.post("/api/price-check")
async def quick_price_check(
    request: Request,
    query: str = Form(""),
    buy_price_gbp: str = Form(""),
    source: str = Form("retail"),
):
    user = get_current_user(request)
    wants_json = "application/json" in (request.headers.get("accept") or "")
    if user is None:
        if wants_json:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
        return login_redirect(request)

    parsed_price: float | None = None
    raw_price = (buy_price_gbp or "").strip().lstrip("£").replace(",", "")
    if raw_price:
        try:
            parsed_price = float(raw_price)
        except ValueError:
            parsed_price = None

    clean_query, price = parse_quick_input(query, parsed_price)
    if len(clean_query) < 2:
        msg = "Enter a product name or model number (for example: Milwaukee M18FPD3-0)."
        if wants_json:
            return JSONResponse({"status": "error", "detail": msg}, status_code=400)
        return _render_check_response(request, user, check_error=msg, query=query, price_text=buy_price_gbp, source=source, status_code=400)
    if price is None or price <= 0 or price > 50_000:
        msg = "Enter a valid asking price in £ (for example: 90)."
        if wants_json:
            return JSONResponse({"status": "error", "detail": msg}, status_code=400)
        return _render_check_response(request, user, check_error=msg, query=clean_query, price_text=buy_price_gbp, source=source, status_code=400)

    pace = request.app.state.scan_pace
    own, together = pace[bool(user.is_admin)], pace["members"]
    if own.wait(user.id) or (not user.is_admin and together.wait("all")):
        msg = f"Daily limit reached: you can run {own.limit} quick checks / scans per day."
        if wants_json:
            return JSONResponse({"status": "limit", "detail": msg}, status_code=429)
        return _render_check_response(request, user, check_error=msg, query=clean_query, price_text=f"{price:g}", source=source, status_code=429)
    own.add(user.id)
    if not user.is_admin:
        together.add("all")

    settings = request.app.state.settings
    with request.app.state.session_factory() as db:
        runtime = snapshot_settings(get_or_create_runtime_settings(db, settings, user.id))

    msg = "No recent UK sold prices found for that search. Try a shorter model number (e.g. M18FPD3-0)."
    try:
        analysis = await analyze_text_check(
            request.app.state.research_engine,
            clean_query,
            price,
            runtime,
            source=source,
        )
    except NoSalesFound as exc:
        analysis, msg = None, f"Couldn't price {exc.title[:120]}: {exc.why}."
    except Exception as exc:
        logger.warning("Quick price check failed for user %s (%s): %s", user.id, clean_query[:60], exc)
        analysis = None

    if analysis is None:
        if wants_json:
            return JSONResponse({"status": "not_found", "detail": msg}, status_code=422)
        return _render_check_response(request, user, check_error=msg, query=clean_query, price_text=f"{price:g}", source=source, status_code=422)

    deal = build_deal_from_analysis(
        analysis,
        lead_meta={
            "guild_name": "Quick Price Check",
            "channel_name": "price_check",
            "channel_id": "",
            "raw_text": f"Quick Check ({source}): {clean_query} @ £{price:.2f}",
        },
        owner_user_id=user.id,
    )
    with request.app.state.session_factory() as db:
        db.add(deal)
        db.commit()
        deal_id = deal.id

    report_url = f"/reports/{deal_id}"
    verdict = build_verdict(analysis, runtime, source=source, report_url=report_url)
    logger.info("Quick check by user %s -> %s (%s @ £%.2f -> %s)", user.id, deal_id, clean_query[:40], price, verdict["verdict"])

    if wants_json:
        return {"status": "ok", "report_id": deal_id, **verdict}
    return _render_check_response(
        request,
        user,
        result=verdict,
        query=clean_query,
        price_text=f"{price:g}",
        source=source,
    )

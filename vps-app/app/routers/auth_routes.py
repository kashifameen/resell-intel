"""Session-based login and logout routes for the web dashboard and reports."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import (
    clear_session_cookie,
    is_authenticated,
    set_session_cookie,
    verify_password,
)

router = APIRouter(tags=["auth"])


def _safe_next_url(raw_next: str | None) -> str:
    if not raw_next or not raw_next.startswith("/") or raw_next.startswith("//"):
        return "/"
    return raw_next


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/"):
    settings = request.app.state.settings
    if is_authenticated(request, settings.session_secret):
        return RedirectResponse(url=_safe_next_url(next), status_code=303)

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "next_url": _safe_next_url(next),
            "error": None,
        },
    )


@router.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request,
    password: str = Form(...),
    next_url: str = Form(default="/"),
):
    settings = request.app.state.settings
    target = _safe_next_url(next_url)

    if not verify_password(password, settings.dashboard_password):
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "next_url": target,
                "error": "Incorrect dashboard password.",
            },
            status_code=401,
        )

    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response = RedirectResponse(url=target, status_code=303)
    set_session_cookie(response, settings.session_secret, secure=is_https)
    return response


@router.post("/logout")
async def logout():
    response = RedirectResponse(url="/login", status_code=303)
    clear_session_cookie(response)
    return response

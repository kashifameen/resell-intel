"""Accounts: email/password login, invite-code registration, logout, and Sign in with Microsoft (OAuth2 + PKCE)."""

from __future__ import annotations

import hmac
import logging
import re
import secrets

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select

from app.auth import (
    clear_session_cookie,
    get_current_user,
    request_is_https,
    set_session_cookie,
    sign_value,
    unsign_value,
)
from app.models import OAuthMailAccount, User
from app.security import hash_password, verify_password_hash
from app.services import microsoft
from app.services.order_importer import get_cipher

logger = logging.getLogger("resell-intel.auth")

router = APIRouter(tags=["auth"])

MS_STATE_COOKIE = "resell_intel_ms_oauth"
MS_STATE_SALT = "resell-intel-ms-oauth-v1"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _safe_next_url(raw_next: str | None) -> str:
    if not raw_next or not raw_next.startswith("/") or raw_next.startswith("//"):
        return "/"
    return raw_next


def _render(request: Request, name: str, status_code: int = 200, **context):
    settings = request.app.state.settings
    return request.app.state.templates.TemplateResponse(
        request=request,
        name=name,
        context={
            "microsoft_enabled": settings.microsoft_configured,
            "registration_enabled": settings.open_registration or bool(settings.registration_invite_code),
            "invite_required": not settings.open_registration,
            **context,
        },
        status_code=status_code,
    )


def _login_response(request: Request, user_id: int, target: str) -> RedirectResponse:
    response = RedirectResponse(url=_safe_next_url(target), status_code=303)
    set_session_cookie(response, request.app.state.settings.session_secret, user_id, secure=request_is_https(request))
    return response


def _invite_ok(settings, code: str) -> bool:
    if settings.open_registration:
        return True
    expected = settings.registration_invite_code or ""
    return bool(expected) and hmac.compare_digest((code or "").strip().encode(), expected.encode())


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/", error: str = ""):
    if get_current_user(request) is not None:
        return RedirectResponse(url=_safe_next_url(next), status_code=303)
    return _render(request, "login.html", next_url=_safe_next_url(next), error=error or None, email="")


@router.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request,
    email: str = Form(default=""),
    password: str = Form(...),
    next_url: str = Form(default="/"),
):
    target = _safe_next_url(next_url)
    cleaned = email.strip().lower()
    with request.app.state.session_factory() as db:
        user = db.execute(select(User).where(func.lower(User.email) == cleaned)).scalar_one_or_none()
    if user is None or not verify_password_hash(password, user.password_hash):
        return _render(
            request, "login.html", status_code=401, next_url=target, error="Incorrect email or password.", email=cleaned
        )
    return _login_response(request, user.id, target)


@router.get("/register", response_class=HTMLResponse)
async def register_page(request: Request, invite: str = "", next: str = "/", error: str = ""):
    if get_current_user(request) is not None:
        return RedirectResponse(url=_safe_next_url(next), status_code=303)
    return _render(
        request, "register.html", error=error or None, invite=invite, email="", display_name="", next_url=_safe_next_url(next)
    )


@router.post("/register", response_class=HTMLResponse)
async def register_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    display_name: str = Form(default=""),
    invite_code: str = Form(default=""),
    next_url: str = Form(default="/"),
    website: str = Form(default=""),
):
    settings = request.app.state.settings
    cleaned = email.strip().lower()
    target = _safe_next_url(next_url)
    form_ctx = {"invite": invite_code, "email": cleaned, "display_name": display_name, "next_url": target}

    if website.strip():  # honeypot: humans never see this field
        logger.info("Rejected bot registration attempt for %s", cleaned)
        return _render(request, "register.html", status_code=400, error="Registration failed.", **form_ctx)

    if not _invite_ok(settings, invite_code):
        return _render(request, "register.html", status_code=403, error="Invalid or missing invite code.", **form_ctx)
    if not EMAIL_RE.match(cleaned):
        return _render(request, "register.html", status_code=400, error="Please enter a valid email address.", **form_ctx)
    if len(password) < 8:
        return _render(request, "register.html", status_code=400, error="Password must be at least 8 characters.", **form_ctx)

    with request.app.state.session_factory() as db:
        if db.execute(select(User.id).where(func.lower(User.email) == cleaned)).scalar_one_or_none() is not None:
            return _render(request, "register.html", status_code=409, error="An account with that email already exists.", **form_ctx)
        user = User(
            email=cleaned,
            password_hash=hash_password(password),
            display_name=(display_name.strip() or cleaned.split("@")[0])[:120],
            is_admin=False,
        )
        db.add(user)
        db.commit()
        user_id = user.id
    logger.info("Registered new user %s (id=%s)", cleaned, user_id)
    return _login_response(request, user_id, target)


@router.post("/logout")
async def logout():
    response = RedirectResponse(url="/login", status_code=303)
    clear_session_cookie(response)
    return response


def start_microsoft_flow(request: Request, *, mode: str, scopes: str, user_id: int | None = None, next_url: str = "/", invite: str = "") -> RedirectResponse:
    settings = request.app.state.settings
    verifier, challenge = microsoft.new_pkce_pair()
    state = secrets.token_urlsafe(24)
    url = microsoft.build_authorize_url(settings, state=state, code_challenge=challenge, scopes=scopes)
    response = RedirectResponse(url=url, status_code=303)
    response.set_cookie(
        MS_STATE_COOKIE,
        sign_value(
            settings.session_secret,
            {"state": state, "verifier": verifier, "mode": mode, "uid": user_id, "next": next_url, "invite": invite, "scopes": scopes},
            MS_STATE_SALT,
        ),
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=request_is_https(request),
        path="/",
    )
    return response


@router.get("/auth/microsoft/login")
async def microsoft_login(request: Request, next: str = "/", invite: str = ""):
    settings = request.app.state.settings
    if not settings.microsoft_configured:
        return RedirectResponse(url="/login?error=Microsoft+sign-in+is+not+configured", status_code=303)
    return start_microsoft_flow(
        request, mode="signin", scopes=microsoft.SIGNIN_SCOPES, next_url=_safe_next_url(next), invite=invite
    )


@router.get("/auth/microsoft/callback")
async def microsoft_callback(request: Request, code: str = "", state: str = "", error: str = "", error_description: str = ""):
    settings = request.app.state.settings
    raw_cookie = request.cookies.get(MS_STATE_COOKIE, "")
    flow = unsign_value(settings.session_secret, raw_cookie, MS_STATE_SALT, 600) if raw_cookie else None

    def _fail(msg: str, target: str = "/login") -> RedirectResponse:
        sep = "&" if "?" in target else "?"
        resp = RedirectResponse(url=f"{target}{sep}error={msg.replace(' ', '+')[:160]}", status_code=303)
        resp.delete_cookie(MS_STATE_COOKIE, path="/")
        return resp

    if error:
        return _fail(f"Microsoft sign-in cancelled: {error_description or error}")
    if not flow or not code or not hmac.compare_digest(str(flow.get("state", "")), state or ""):
        return _fail("Microsoft sign-in expired or state mismatch. Please try again")

    try:
        tokens = await microsoft.exchange_code(
            settings,
            code=code,
            code_verifier=flow["verifier"],
            scopes=flow.get("scopes") or microsoft.SIGNIN_SCOPES,
            http_client=getattr(request.app.state, "oauth_http_client", None),
        )
    except Exception as exc:
        logger.warning("Microsoft token exchange failed: %s", exc)
        return _fail("Microsoft token exchange failed")

    claims = microsoft.decode_id_token_claims(tokens.get("id_token", ""))
    ms_email = microsoft.claims_email(claims)
    ms_oid = str(claims.get("oid") or claims.get("sub") or "")[:64] or None
    mode = flow.get("mode")

    if mode == "mail":
        user_id = flow.get("uid")
        current = get_current_user(request)
        if current is None or current.id != user_id:
            return _fail("Please sign in before connecting your mailbox")
        cipher = get_cipher(settings)
        with request.app.state.session_factory() as db:
            account = db.execute(
                select(OAuthMailAccount).where(OAuthMailAccount.user_id == user_id, OAuthMailAccount.provider == "microsoft")
            ).scalar_one_or_none()
            if account is None:
                account = OAuthMailAccount(user_id=user_id, provider="microsoft")
                db.add(account)
            account.email = ms_email
            account.encrypted_access_token = cipher.encrypt(tokens.get("access_token", ""))
            if tokens.get("refresh_token"):
                account.encrypted_refresh_token = cipher.encrypt(tokens["refresh_token"])
            account.expires_at = microsoft.expires_at_from(tokens)
            account.last_error = ""
            db.commit()
        resp = RedirectResponse(url="/settings?mail=connected#mail", status_code=303)
        resp.delete_cookie(MS_STATE_COOKIE, path="/")
        return resp

    # Sign in with Microsoft
    if not ms_email and not ms_oid:
        return _fail("Microsoft did not return an email address")
    with request.app.state.session_factory() as db:
        user = None
        if ms_oid:
            user = db.execute(select(User).where(User.ms_oid == ms_oid)).scalar_one_or_none()
        if user is None and ms_email:
            user = db.execute(select(User).where(func.lower(User.email) == ms_email)).scalar_one_or_none()
        if user is None:
            if not _invite_ok(settings, flow.get("invite", "")):
                return _fail("No account for this Microsoft email. Register with an invite code first", "/register")
            user = User(
                email=ms_email,
                password_hash="",
                display_name=str(claims.get("name") or ms_email.split("@")[0])[:120],
                ms_oid=ms_oid,
            )
            db.add(user)
        elif ms_oid and not user.ms_oid:
            user.ms_oid = ms_oid
        db.commit()
        user_id = user.id

    resp = _login_response(request, user_id, flow.get("next") or "/")
    resp.delete_cookie(MS_STATE_COOKIE, path="/")
    return resp

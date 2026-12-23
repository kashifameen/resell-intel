"""Accounts: email/password login, invite-code registration, logout, and Sign in with Microsoft (OAuth2 + PKCE)."""

from __future__ import annotations

import hmac
import logging
import re
import secrets
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select, update

from app.auth import (
    clear_session_cookie,
    get_current_user,
    request_is_https,
    safe_next,
    set_session_cookie,
    sign_value,
    unsign_value,
)
from app.database import admin_addresses
from app.models import OAuthMailAccount, User
from app.protect import request_address
from app.security import TooBusy, check_password, hash_password_async, outdated, weak_password
from app.services import microsoft
from app.services.order_importer import get_cipher

logger = logging.getLogger("resell-intel.auth")

router = APIRouter(tags=["auth"])

MS_STATE_COOKIE = "resell_intel_ms_oauth"
MS_STATE_SALT = "resell-intel-ms-oauth-v1"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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


def _login_response(request: Request, user_id: int, target: str, epoch: int = 0) -> RedirectResponse:
    response = RedirectResponse(url=safe_next(target), status_code=303)
    set_session_cookie(response, request.app.state.settings.session_secret, user_id, secure=request_is_https(request), epoch=epoch)
    return response


def _minutes(seconds: int) -> str:
    n = max(1, round(seconds / 60))
    return f"{n} minute{'' if n == 1 else 's'}" if n < 90 else f"{round(n / 60)} hours"


def _invite_ok(settings, code: str, email: str = "") -> bool:
    if settings.open_registration and email not in admin_addresses(settings):  # those become admins: never without the code
        return True
    expected = settings.registration_invite_code or ""
    return bool(expected) and hmac.compare_digest((code or "").strip().encode(), expected.encode())


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/", error: str = ""):
    if get_current_user(request) is not None:
        return RedirectResponse(url=safe_next(next), status_code=303)
    return _render(request, "login.html", next_url=safe_next(next), error=error or None, email="")


@router.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request,
    email: str = Form(default=""),
    password: str = Form(...),
    next_url: str = Form(default="/"),
):
    target = safe_next(next_url)
    cleaned = email.strip().lower()[:320]

    def again(status_code: int, words: str):
        return _render(request, "login.html", status_code=status_code, next_url=target, error=words, email=cleaned)

    guard, address = request.app.state.sign_in_guard, request_address(request)
    if seconds := guard.wrong.wait(address):
        return again(429, f"Too many wrong passwords. Please try again in {_minutes(seconds)}.")
    guard.wrong.add(address)  # counted before it is checked, so that many at once do not slip through
    with request.app.state.session_factory() as db:
        user = db.execute(select(User).where(func.lower(User.email) == cleaned)).scalar_one_or_none()
    try:
        right = await check_password(password, user.password_hash if user else "")
        fresh = await hash_password_async(password) if right and outdated(user.password_hash) else ""
    except TooBusy:
        return again(503, "The app is busy. Please try again in a minute.")
    if not right:
        if user is not None:
            await guard.guessed(user)
        return again(401, "Incorrect email or password.")
    guard.wrong.undo(address)
    if fresh:
        with request.app.state.session_factory() as db:
            db.execute(update(User).where(User.id == user.id, User.password_hash == user.password_hash).values(password_hash=fresh))
            db.commit()
    return _login_response(request, user.id, target, user.session_epoch or 0)


@router.get("/register", response_class=HTMLResponse)
async def register_page(request: Request, invite: str = "", next: str = "/", error: str = ""):
    if get_current_user(request) is not None:
        return RedirectResponse(url=safe_next(next), status_code=303)
    return _render(
        request, "register.html", error=error or None, invite=invite, email="", display_name="", next_url=safe_next(next)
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
    target = safe_next(next_url)
    form_ctx = {"invite": invite_code, "email": cleaned, "display_name": display_name, "next_url": target}

    if website.strip():  # honeypot: humans never see this field
        logger.info("Rejected a bot's registration attempt")
        return _render(request, "register.html", status_code=400, error="Registration failed.", **form_ctx)

    if not _invite_ok(settings, invite_code, cleaned):
        return _render(request, "register.html", status_code=403, error="Invalid or missing invite code.", **form_ctx)
    if not EMAIL_RE.match(cleaned) or len(cleaned) > 254:
        return _render(request, "register.html", status_code=400, error="Please enter a valid email address.", **form_ctx)
    if weak := weak_password(password, cleaned):
        return _render(request, "register.html", status_code=400, error=weak, **form_ctx)
    guard, address = request.app.state.sign_in_guard, request_address(request)
    if seconds := max(guard.sign_ups.wait(address), guard.all_sign_ups.wait("all")):
        return _render(request, "register.html", status_code=429, error=f"Too many new accounts today. Please try again in {_minutes(seconds)}.", **form_ctx)
    guard.sign_ups.add(address)  # an address that already has an account counts too: else this page could be asked who has one
    try:
        hashed = await hash_password_async(password)
    except TooBusy:
        return _render(request, "register.html", status_code=503, error="The app is busy. Please try again in a minute.", **form_ctx)

    with request.app.state.session_factory() as db:
        if db.execute(select(User.id).where(func.lower(User.email) == cleaned)).scalar_one_or_none() is not None:
            return _render(request, "register.html", status_code=409, error="An account with that email already exists.", **form_ctx)
        user = User(
            email=cleaned,
            password_hash=hashed,
            display_name=(display_name.strip() or cleaned.split("@")[0])[:120],
            is_admin=False,
        )
        db.add(user)
        db.commit()
        user_id = user.id
    guard.all_sign_ups.add("all")
    logger.info("Registered new user (id=%s)", user_id)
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
        request, mode="signin", scopes=microsoft.SIGNIN_SCOPES, next_url=safe_next(next), invite=invite
    )


@router.get("/auth/microsoft/callback")
async def microsoft_callback(request: Request, code: str = "", state: str = "", error: str = "", error_description: str = ""):
    settings = request.app.state.settings
    raw_cookie = request.cookies.get(MS_STATE_COOKIE, "")
    flow = unsign_value(settings.session_secret, raw_cookie, MS_STATE_SALT, 600) if raw_cookie else None

    def _fail(msg: str, target: str = "/login") -> RedirectResponse:
        sep = "&" if "?" in target else "?"
        resp = RedirectResponse(url=f"{target}{sep}error={quote_plus(msg[:160])}", status_code=303)
        resp.delete_cookie(MS_STATE_COOKIE, path="/")
        return resp

    if error:
        return _fail(f"Microsoft sign-in cancelled: {error_description or error}")
    if not flow or not code or not hmac.compare_digest(str(flow.get("state", "")).encode(), (state or "").encode()):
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

    if mode == "link":
        current = get_current_user(request)
        if current is None or current.id != flow.get("uid") or not ms_oid:
            return _fail("Please sign in before linking Microsoft")
        with request.app.state.session_factory() as db:
            if db.execute(select(User.id).where(User.ms_oid == ms_oid, User.id != current.id)).first():
                return _fail("That Microsoft account is linked to another account here", "/settings")
            db.get(User, current.id).ms_oid = ms_oid
            db.commit()
        resp = RedirectResponse(url="/settings#account", status_code=303)
        resp.delete_cookie(MS_STATE_COOKIE, path="/")
        return resp

    # Sign in with Microsoft: only the account's own id counts. Its email address is whatever its owner's organisation wrote
    # there, so an account with the same address is not opened: its owner links the two while signed in.
    if not ms_email or not ms_oid:
        return _fail("Microsoft did not return an email address")
    with request.app.state.session_factory() as db:
        user = db.execute(select(User).where(User.ms_oid == ms_oid)).scalar_one_or_none()
        if user is None:
            if db.execute(select(User.id).where(func.lower(User.email) == ms_email)).first():
                return _fail("That address already has an account. Sign in with its password, then link Microsoft in Settings")
            if not _invite_ok(settings, flow.get("invite", ""), ms_email):
                return _fail("No account for this Microsoft email. Register with an invite code first", "/register")
            user = User(
                email=ms_email,
                password_hash="",
                display_name=str(claims.get("name") or ms_email.split("@")[0])[:120],
                ms_oid=ms_oid,
            )
            db.add(user)
        db.commit()
        user_id, epoch = user.id, user.session_epoch or 0

    resp = _login_response(request, user_id, flow.get("next") or "/", epoch)
    resp.delete_cookie(MS_STATE_COOKIE, path="/")
    return resp

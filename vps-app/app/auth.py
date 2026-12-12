"""Session-based authentication helpers (optional — disabled by default for 1-tap report access)."""

from __future__ import annotations

import hmac
from urllib.parse import quote

from fastapi import Request, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

SESSION_COOKIE_NAME = "resell_intel_session"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 14  # 14 days


def _get_serializer(session_secret: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(session_secret, salt="resell-intel-auth-v1")


def verify_password(submitted: str, expected: str) -> bool:
    return hmac.compare_digest(submitted.encode("utf-8"), expected.encode("utf-8"))


def create_session_token(session_secret: str) -> str:
    return _get_serializer(session_secret).dumps({"authenticated": True})


def is_authenticated(request: Request, session_secret: str) -> bool:
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        if not settings.dashboard_auth_enabled or not settings.dashboard_password:
            return True

    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return False
    try:
        data = _get_serializer(session_secret).loads(token, max_age=SESSION_MAX_AGE_SECONDS)
        return bool(data.get("authenticated"))
    except (BadSignature, SignatureExpired):
        return False


def set_session_cookie(response: Response, session_secret: str, secure: bool = True) -> None:
    token = create_session_token(session_secret)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def login_redirect(request: Request) -> RedirectResponse:
    next_path = request.url.path
    if request.url.query:
        next_path = f"{next_path}?{request.url.query}"
    safe_next = quote(next_path, safe="/?=&")
    return RedirectResponse(url=f"/login?next={safe_next}", status_code=303)

"""Multi-user session authentication helpers (signed cookie carrying user_id)."""

from __future__ import annotations

from urllib.parse import quote, urlsplit

from fastapi import HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.models import User

SESSION_COOKIE_NAME = "resell_intel_session"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 30  # 30 days (mobile APK stays signed in)


def _get_serializer(session_secret: str, salt: str = "resell-intel-auth-v2") -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(session_secret, salt=salt)


def sign_value(session_secret: str, data: dict, salt: str) -> str:
    return _get_serializer(session_secret, salt).dumps(data)


def unsign_value(session_secret: str, token: str, salt: str, max_age: int) -> dict | None:
    try:
        data = _get_serializer(session_secret, salt).loads(token, max_age=max_age)
        return data if isinstance(data, dict) else None
    except (BadSignature, SignatureExpired):
        return None


def create_session_token(session_secret: str, user_id: int) -> str:
    return _get_serializer(session_secret).dumps({"uid": int(user_id)})


def get_session_user_id(request: Request) -> int | None:
    settings = request.app.state.settings
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    data = unsign_value(settings.session_secret, token, "resell-intel-auth-v2", SESSION_MAX_AGE_SECONDS)
    if not data or "uid" not in data:
        return None
    try:
        return int(data["uid"])
    except (TypeError, ValueError):
        return None


def get_current_user(request: Request) -> User | None:
    """Return the logged-in User (detached) or None. Cached per request."""
    cached = getattr(request.state, "current_user", None)
    if cached is not None:
        return cached
    uid = get_session_user_id(request)
    if uid is None:
        return None
    with request.app.state.session_factory() as db:
        user = db.get(User, uid)
    if user is not None:
        request.state.current_user = user
    return user


def require_api_user(request: Request) -> User:
    user = get_current_user(request)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    return user


def set_session_cookie(response: Response, session_secret: str, user_id: int, secure: bool = True) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=create_session_token(session_secret, user_id),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def request_is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


GUEST_USER_ID = 0


def guest_user() -> User:
    """Transient, never-persisted viewer for public browsing: sees only the shared feed, owns nothing."""
    return User(id=GUEST_USER_ID, email="", display_name="Guest", is_admin=False, password_hash="")


def login_redirect(request: Request, *, signup: bool = False) -> Response:
    """Send anonymous visitors to sign in (or sign up). HTMX calls get HX-Redirect so the whole page navigates."""
    if request.headers.get("hx-request"):
        next_path = request.headers.get("hx-current-url", "") or "/"
        parsed = urlsplit(next_path)
        next_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    else:
        next_path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    safe_next = quote(next_path or "/", safe="/?=&")
    target = f"/{'register' if signup else 'login'}?next={safe_next}"
    if request.headers.get("hx-request"):
        return Response(status_code=200, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)

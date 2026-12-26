"""Multi-user session authentication helpers (signed cookie carrying user_id)."""

from __future__ import annotations

import hmac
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


def create_session_token(session_secret: str, user_id: int, epoch: int = 0) -> str:
    return _get_serializer(session_secret).dumps({"uid": int(user_id), "e": int(epoch)})


def _session(request: Request) -> tuple[int, int] | None:
    """(user, the round of sign-ins it belongs to). Cookies from before rounds were counted belong to round 0."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    data = unsign_value(request.app.state.settings.session_secret, token, "resell-intel-auth-v2", SESSION_MAX_AGE_SECONDS) if token else None
    try:
        return (int(data["uid"]), int(data.get("e", 0))) if data else None
    except (KeyError, TypeError, ValueError):
        return None


def get_current_user(request: Request) -> User | None:
    """Return the logged-in User (detached) or None. Cached per request."""
    cached = getattr(request.state, "current_user", None)
    if cached is not None:
        return cached
    session = _session(request)
    if session is None:
        return None
    with request.app.state.session_factory() as db:
        user = db.get(User, session[0])
    if user is not None and session[1] != (user.session_epoch or 0):  # the password was changed, or "sign out everywhere"
        return None
    if user is not None:
        request.state.current_user = user
    return user


def require_api_user(request: Request) -> User:
    user = get_current_user(request)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    return user


def readers_only(request: Request) -> None:
    """The read-only lists for the scheduled tasks hold posts from a private Discord server. They are open to anyone until
    READER_KEY is set in .env; from then on they ask for it (X-Reader-Key), for the forwarder's key, or for an admin."""
    settings = request.app.state.settings
    if not settings.reader_key.strip():
        return
    given = [(request.headers.get("x-reader-key", ""), settings.reader_key.strip()), (request.headers.get("x-api-key", ""), settings.ingest_secret)]
    if any(right and hmac.compare_digest(key.encode(), right.encode()) for key, right in given):
        return
    user = get_current_user(request)
    if user is None or not user.is_admin:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="This list needs a key.")


def set_session_cookie(response: Response, session_secret: str, user_id: int, secure: bool = True, epoch: int = 0) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=create_session_token(session_secret, user_id, epoch),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def request_is_https(request: Request) -> bool:
    """Also when the proxy in front forgot to say so: the public address is known."""
    public = urlsplit(request.app.state.settings.normalized_base_url)
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https" \
        or (public.scheme == "https" and request.headers.get("host", "").lower() == public.netloc.lower())


def safe_next(raw: str | None) -> str:
    """A path of this app to go on to. Browsers read "/\\site" and "/<tab>/site" as another site's address."""
    if not raw or not raw.startswith("/") or raw[1:2] == "/" or "\\" in raw or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        return "/"
    return raw


GUEST_USER_ID = 0


def guest_user() -> User:
    """Transient, never-persisted viewer for public browsing: sees only the shared feed, owns nothing."""
    return User(id=GUEST_USER_ID, email="", display_name="Guest", is_admin=False, password_hash="")


def login_redirect(request: Request, *, signup: bool = False, back: str = "") -> Response:
    """Send anonymous visitors to sign in (or sign up). HTMX calls get HX-Redirect so the whole page navigates.
    ``back``: the page to come back to when this address only takes a form."""
    if request.headers.get("hx-request"):
        next_path = request.headers.get("hx-current-url", "") or "/"
        parsed = urlsplit(next_path)
        next_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    else:
        next_path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    safe_next = quote(back or next_path or "/", safe="/?=&")
    target = f"/{'register' if signup else 'login'}?next={safe_next}"
    if request.headers.get("hx-request"):
        return Response(status_code=200, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)

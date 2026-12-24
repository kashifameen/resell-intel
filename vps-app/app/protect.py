"""What stands in front of every route: size limits, a pace limit, the same-site check and the security headers.

Plain ASGI, so that a body that is too large is refused while it arrives, before anything reads it into memory."""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import secrets
import time
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders

from app.config import Settings, published

logger = logging.getLogger("resell-intel.protect")

KB = 1024
BODY_LIMIT = 512 * KB
BODY_LIMITS = (("/api/scan", 12 * KB * KB), ("/api/forwarder/", 5 * KB * KB), ("/api/inbound-email", 6 * KB * KB), ("/api/radar", 2 * KB * KB))
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
PAGES_A_MINUTE = 150  # from one address, without the forwarder's key
HTML_ERROR = "<!doctype html><meta name=viewport content='width=device-width'><title>Resell Intel</title><p style='font:16px system-ui;margin:2rem'>{}</p>"

# Scripts and styles come from this app only. Shops' photos come from anywhere, so images may; inline styles set widths.
CSP = "; ".join((
    "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'", "img-src 'self' https: data: blob:", "font-src 'self'",
    "connect-src 'self'", "worker-src 'self'", "manifest-src 'self'", "object-src 'none'", "base-uri 'none'", "frame-ancestors 'none'",
    "form-action 'self' https://login.microsoftonline.com",
))


def made_secret_file(settings: Settings) -> Path | None:
    """Where a session secret made by the app itself is kept: beside the database."""
    url = settings.database_url
    return Path(url.replace("sqlite:///", "", 1)).with_name("session_secret") if url.startswith("sqlite:///") and not url.endswith(":memory:") else None


def use_no_published_secret(settings: Settings) -> None:
    """The defaults and the examples in .env.example can be read by anyone, so none of them may open anything.

    A missing SESSION_SECRET is replaced by one made here and kept beside the database; every other one counts as not set."""
    for name in ("ingest_secret", "registration_invite_code", "inbound_email_secret", "admin_password", "dashboard_password", "gemini_api_key"):
        if getattr(settings, name) and published(getattr(settings, name)):
            logger.error("%s in .env is the example from the public repository. It is ignored until you set your own.", name.upper())
            setattr(settings, name, "")
    if not published(settings.session_secret):
        if len(settings.session_secret) < 24:
            logger.warning("SESSION_SECRET in .env is short. Use 32 random characters or more.")
        return
    made, path = secrets.token_urlsafe(48), made_secret_file(settings)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                f.write(made)
        except FileExistsError:
            made = path.read_text().strip() or made
    logger.error("SESSION_SECRET is not set in .env (or is the public example). One made here is used; set your own in .env.")
    settings.session_secret_was, settings.session_secret, settings.session_secret_made_here = settings.session_secret, made, True


class Pace:
    """At most ``limit`` in ``seconds`` for each key. Kept in memory: a restart forgets it, which harms nobody."""

    def __init__(self, limit: int, seconds: float, clock=time.monotonic, keys: int = 5000) -> None:
        self.limit, self.seconds, self._clock, self._keys = limit, seconds, clock, keys
        self._seen: OrderedDict[object, deque[float]] = OrderedDict()

    def wait(self, key: object) -> int:
        """Seconds until the next one is allowed; 0: now. A limit of 0 allows none."""
        if self.limit <= 0:
            return int(self.seconds)
        times, now = self._seen.get(key), self._clock()
        while times and now - times[0] >= self.seconds:
            times.popleft()
        return max(1, int(self.seconds - (now - times[0])) + 1) if times and len(times) >= self.limit else 0

    def add(self, key: object) -> None:
        self._seen.setdefault(key, deque(maxlen=self.limit)).append(self._clock())
        self._seen.move_to_end(key)
        while len(self._seen) > self._keys:
            self._seen.popitem(last=False)

    def undo(self, key: object) -> None:
        """The last one turned out not to count."""
        if self._seen.get(key):
            self._seen[key].pop()


class SignInGuard:
    """Slows down guessing. By address, never by account alone: else a stranger could lock the owner out."""

    def __init__(self, alert=None) -> None:
        self.wrong = Pace(10, 15 * 60)  # wrong passwords from one address, or tried by one signed-in user
        self.sign_ups = Pace(5, 24 * 3600)  # new accounts from one address
        self.all_sign_ups = Pace(40, 24 * 3600)
        self._aimed_at = Pace(50, 3600)  # wrong passwords for one account, from anywhere
        self._told = Pace(1, 12 * 3600)
        self.alert = alert  # async (title, body): tells the admin

    async def guessed(self, user) -> None:
        """A wrong password for an account that exists."""
        self._aimed_at.add(user.id)
        if self._aimed_at.wait(user.id) and not self._told.wait(user.id):
            self._told.add(user.id)
            logger.warning("50 wrong passwords within an hour for user %s", user.id)
            if self.alert is not None and user.is_admin:
                await self.alert("Someone is guessing your password", "50 wrong passwords were tried on an admin account within an hour. "
                                 "Guessing is slowed down, so a long password holds. If yours is short or used elsewhere, change it in Settings.")


def address_of(headers: Headers, client: tuple | None) -> str:
    """The visitor's address: the one our own proxy wrote, which is the last. The ones before it are whatever the visitor claims."""
    said = headers.get("x-forwarded-for", "").split(",")[-1].strip() or (client[0] if client else "")
    try:
        ip = ipaddress.ip_address(said)
    except ValueError:
        return said[:64]
    return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)  # one home has a whole /64


def request_address(request) -> str:
    return address_of(request.headers, request.scope.get("client"))


def from_elsewhere(headers: Headers, public_host: str) -> bool:
    """Was this sent by a page of another site? Programs (the forwarder, webhooks) say nothing about it and are let through."""
    origin, site = headers.get("origin"), headers.get("sec-fetch-site", "")
    if origin and origin != "null":
        return urlsplit(origin).netloc.lower() not in {headers.get("host", "").lower(), public_host}
    if origin == "null":
        return site != "same-origin"
    return site in ("cross-site", "same-site")


class _TooBig(Exception):
    pass


class Protect:
    def __init__(self, app, settings) -> None:
        self.app, self.settings = app, settings
        self.pace = Pace(PAGES_A_MINUTE, 60)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers, path, method = Headers(scope=scope), scope["path"], scope["method"]
        public = urlsplit(self.settings.normalized_base_url)
        https = scope.get("scheme") == "https" or headers.get("x-forwarded-proto") == "https"
        api = path.startswith("/api/")
        limit = next((most for start, most in BODY_LIMITS if path.startswith(start)), BODY_LIMIT)
        started = False

        async def dressed(message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                out = MutableHeaders(scope=message)
                out.setdefault("X-Content-Type-Options", "nosniff")
                out.setdefault("X-Frame-Options", "DENY")
                out.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                out.setdefault("Permissions-Policy", "geolocation=(), microphone=(), payment=(), usb=()")
                out.setdefault("Cross-Origin-Opener-Policy", "same-origin")
                if https:
                    out.setdefault("Strict-Transport-Security", "max-age=31536000")  # not for the domain's other sites
                if out.get("content-type", "").startswith("text/html"):
                    out.setdefault("Content-Security-Policy", CSP)
                    out.setdefault("Cache-Control", "no-store, private")
            await send(message)

        async def refuse(status: int, words: str, retry: int = 0) -> None:
            body = (json.dumps({"detail": words}) if api else HTML_ERROR.format(words)).encode()
            kind = b"application/json" if api else b"text/html; charset=utf-8"
            extra = [(b"retry-after", str(retry).encode())] if retry else []
            await dressed({"type": "http.response.start", "status": status, "headers": [(b"content-type", kind), (b"content-length", str(len(body)).encode()), (b"connection", b"close"), *extra]})
            await send({"type": "http.response.body", "body": body})

        key = headers.get("x-api-key", "")
        trusted = bool(key and self.settings.ingest_secret) and hmac.compare_digest(key.encode(), self.settings.ingest_secret.encode())
        if not trusted and path != "/health" and not path.startswith("/static/"):
            visitor = address_of(headers, scope.get("client"))
            if retry := self.pace.wait(visitor):
                return await refuse(429, "That was a lot of requests in one minute. Please wait a moment and try again.", retry)
            self.pace.add(visitor)
        if method in UNSAFE and from_elsewhere(headers, public.netloc.lower()):
            logger.warning("Refused a %s to %s sent from another site", method, path)
            return await refuse(403, "This was sent from another website, so it was not carried out. Open the app itself and try again.")
        said = headers.get("content-length", "")
        if said.isdigit() and int(said) > limit:
            return await refuse(413, "That is too large.")

        got, too_big = 0, False

        async def counted():
            nonlocal got, too_big
            message = await receive()
            if message["type"] == "http.request":
                got += len(message.get("body", b""))
                if got > limit:
                    too_big = True
                    raise _TooBig
            return message

        async def unless_too_big(message) -> None:
            if not too_big:  # a route that answers "bad body" because reading it was stopped is not the answer to give
                await dressed(message)

        try:
            await self.app(scope, counted, unless_too_big)
        except _TooBig:
            pass
        if too_big and not started:
            await refuse(413, "That is too large.")

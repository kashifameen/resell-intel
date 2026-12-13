"""Microsoft identity platform (OAuth2 Authorization Code + PKCE) and Graph helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from app.config import Settings

SIGNIN_SCOPES = "openid profile email"
MAIL_SCOPES = "openid profile email offline_access Mail.Read"


def new_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(settings: Settings, *, state: str, code_challenge: str, scopes: str) -> str:
    params = {
        "client_id": settings.ms_client_id,
        "response_type": "code",
        "redirect_uri": settings.ms_redirect_uri,
        "response_mode": "query",
        "scope": scopes,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{settings.ms_authority.rstrip('/')}/authorize?{urlencode(params)}"


async def _token_request(settings: Settings, data: dict, http_client: httpx.AsyncClient | None) -> dict:
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=15.0)
    try:
        resp = await client.post(
            f"{settings.ms_authority.rstrip('/')}/token",
            data={"client_id": settings.ms_client_id, "client_secret": settings.ms_client_secret, **data},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        payload = resp.json() if resp.content else {}
        if resp.status_code != 200:
            raise RuntimeError(
                f"Microsoft token endpoint HTTP {resp.status_code}: {payload.get('error_description') or payload.get('error') or resp.text[:200]}"
            )
        return payload
    finally:
        if owns:
            await client.aclose()


async def exchange_code(
    settings: Settings, *, code: str, code_verifier: str, scopes: str, http_client: httpx.AsyncClient | None = None
) -> dict:
    return await _token_request(
        settings,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.ms_redirect_uri,
            "code_verifier": code_verifier,
            "scope": scopes,
        },
        http_client,
    )


async def refresh_tokens(settings: Settings, *, refresh_token: str, http_client: httpx.AsyncClient | None = None) -> dict:
    return await _token_request(
        settings,
        {"grant_type": "refresh_token", "refresh_token": refresh_token, "scope": MAIL_SCOPES},
        http_client,
    )


def expires_at_from(token_payload: dict) -> datetime:
    try:
        seconds = int(token_payload.get("expires_in", 3600))
    except (TypeError, ValueError):
        seconds = 3600
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def decode_id_token_claims(id_token: str) -> dict:
    """Decode (without signature verification) the id_token received directly from the token endpoint over TLS."""
    try:
        payload_b64 = id_token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        return json.loads(base64.urlsafe_b64decode(payload_b64.encode("ascii")))
    except (IndexError, ValueError, json.JSONDecodeError):
        return {}


def claims_email(claims: dict) -> str:
    return str(claims.get("email") or claims.get("preferred_username") or "").strip().lower()

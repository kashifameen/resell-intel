"""Password hashing (stdlib scrypt) and symmetric token encryption (Fernet) helpers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
from concurrent.futures import ThreadPoolExecutor

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 5  # with N=2**14: today's advice (OWASP), at 16 MB for each check
MAX_PASSWORD = 200
MIN_PASSWORD = 10
_COMMON = {"password", "passw0rd", "qwertyuiop", "1234567890", "0123456789", "letmein", "iloveyou", "football", "liverpool", "welcome", "abc123", "admin", "changeme"}

# two at a time, away from the event loop: a check takes about 0.15 s, and everything else must go on meanwhile
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="passwords")
_WAITING_MAX = 20


class TooBusy(Exception):
    """More passwords are waiting to be checked than anyone honest would send."""


async def _apart(work, *args):
    if _POOL._work_queue.qsize() >= _WAITING_MAX:
        raise TooBusy
    return await asyncio.get_running_loop().run_in_executor(_POOL, work, *args)


def weak_password(password: str, email: str = "") -> str:
    """Why this one cannot be used, or ""."""
    if len(password) < MIN_PASSWORD:
        return f"Please use at least {MIN_PASSWORD} characters for the password."
    if len(password) > MAX_PASSWORD:
        return f"Please use at most {MAX_PASSWORD} characters for the password."
    plain = password.lower().strip("0123456789!?.*-_ ")
    if len(set(password)) < 4 or plain in _COMMON or password.lower() in _COMMON or (email and password.lower() in (email.lower(), email.lower().split("@")[0])):
        return "That password is one of the first that would be guessed. Please choose another."
    return ""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N,
        _SCRYPT_R,
        _SCRYPT_P,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password_hash(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


async def hash_password_async(password: str) -> str:
    return await _apart(hash_password, password)


_NOBODY = ""


async def check_password(password: str, stored: str) -> bool:
    """Takes as long for an address without an account, so that the time does not tell which addresses have one."""
    global _NOBODY
    if len(password) > MAX_PASSWORD:
        return False
    if not stored:
        _NOBODY = _NOBODY or await _apart(hash_password, secrets.token_urlsafe(16))
        await _apart(verify_password_hash, password, _NOBODY)
        return False
    if await _apart(verify_password_hash, password, stored):
        return True
    if outdated(stored):  # it was quicker to check: the rest of the time is made up
        await _apart(_make_up_time, password, stored)
    return False


def _make_up_time(password: str, stored: str) -> None:
    n, r, p = (int(x) if x.isdigit() else 0 for x in f"{stored}$$$$".split("$")[1:4])
    left = _SCRYPT_P - p if (n, r) == (_SCRYPT_N, _SCRYPT_R) else _SCRYPT_P
    if left > 0:
        hashlib.scrypt(password.encode("utf-8"), salt=b"time", n=_SCRYPT_N, r=_SCRYPT_R, p=left, dklen=32)


def outdated(stored: str) -> bool:
    """Made with older, cheaper settings: worth making anew while the password is at hand."""
    return not (stored or "").startswith(f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}$")


class TokenCipher:
    """Fernet cipher keyed by TOKEN_ENCRYPTION_KEY, or derived from SESSION_SECRET via HKDF-SHA256."""

    def __init__(self, token_encryption_key: str, session_secret: str) -> None:
        if token_encryption_key:
            key = token_encryption_key.encode("ascii")
        else:
            derived = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=b"resell-intel-oauth-token-v1",
                info=b"oauth-mail-tokens",
            ).derive(session_secret.encode("utf-8"))
            key = base64.urlsafe_b64encode(derived)
        self._fernet = Fernet(key)

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken:
            return ""

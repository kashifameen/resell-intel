"""The app's own scripts, styles and icons under /static, with a version in the address so a new release is picked up at once."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Callable

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).resolve().parent / "static"


class _Kept(StaticFiles):
    """An address with ?v= never changes its content, so it may be kept for a year; one without is checked each time."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"") or path.startswith("fonts/")  # a font file never changes
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "no-cache"
        return response


@lru_cache(maxsize=None)
def _version(name: str) -> str:
    return hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:10]


def static_url(name: str) -> str:
    return f"/static/{name}?v={_version(name)}"


def mount_static(application: FastAPI) -> Callable[[str], str]:
    application.mount("/static", _Kept(directory=str(STATIC_DIR)), name="static")
    return static_url

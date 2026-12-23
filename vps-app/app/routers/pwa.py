"""What makes the site installable: the manifest, the service worker, and the page shown without a connection."""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse

from app.static_files import STATIC_DIR, static_url

router = APIRouter(tags=["pwa"])
# Kept on the phone so that a page needs nothing but its own text; everything else under /static is kept once it was used
SHELL = ("app.css", "app.js", "feed.js", "htmx.min.js", "native.js", "charts.js", "icons/icon-192.png", "icons/icon-32.png")
FONTS = ("/static/fonts/inter.woff2", "/static/fonts/jetbrains-mono.woff2")


def _manifest() -> dict:
    icon = lambda name, size, purpose: {"src": static_url(f"icons/{name}"), "sizes": f"{size}x{size}", "type": "image/png", "purpose": purpose}  # noqa: E731
    return {
        "id": "/", "name": "Resell Intel UK", "short_name": "Resell Intel", "description": "UK flip deals, priced against real eBay sales.",
        "start_url": "/", "scope": "/", "display": "standalone", "orientation": "any", "lang": "en-GB", "categories": ["shopping", "finance"],
        "background_color": "#070b14", "theme_color": "#070b14",
        "icons": [icon("icon-192.png", 192, "any"), icon("icon-512.png", 512, "any"), icon("icon-maskable-512.png", 512, "maskable")],
        "shortcuts": [{"name": name, "url": url, "icons": [icon("icon-192.png", 192, "any")]}
                      for name, url in (("Scan a shelf price", "/scan"), ("Holdings", "/holdings"), ("Ledger", "/ledger"))],
    }


@router.get("/manifest.json")
async def manifest() -> Response:
    return Response(json.dumps(_manifest(), ensure_ascii=False), media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=3600"})


@lru_cache(maxsize=1)
def _worker() -> str:
    addresses = [static_url(name) for name in SHELL] + list(FONTS) + ["/offline"]
    code = (STATIC_DIR / "sw.js").read_text(encoding="utf-8")
    version = hashlib.sha256((code + "".join(addresses)).encode()).hexdigest()[:10]
    return code.replace("'__VERSION__'", json.dumps(version)).replace("['__SHELL__']", json.dumps(addresses))


@router.get("/sw.js")
async def service_worker() -> Response:
    """From the top of the site, so that it covers all of it. The browser asks again each time it looks for a new one."""
    return Response(_worker(), media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/offline", response_class=HTMLResponse)
async def offline(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(request=request, name="offline.html", context={"current_user": None})

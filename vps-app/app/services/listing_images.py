"""Download a lead's listing photos so the vision model can identify the items (not just read the title)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx

logger = logging.getLogger("resell-intel.images")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SUPPORTED_MIME = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif", "image/gif"}
# Marketplace listing pages whose og:image is the seller's own photo (worth fetching when Discord had none)
OG_IMAGE_HOSTS = ("vinted.co.uk", "vinted.com", "ebay.co.uk", "ebay.com", "depop.com", "facebook.com")
OG_IMAGE_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)(?::secure_url)?["\'][^>]*content=["\']([^"\']+)', re.I
)
OG_IMAGE_RE_REV = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']', re.I
)


@dataclass
class ListingImage:
    url: str
    data: bytes
    mime_type: str


def is_safe_public_url(url: str) -> bool:
    """https only, and never an IP literal in a private range or a bare internal hostname (e.g. "ntfy")."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith((".local", ".internal", ".lan", ".localhost")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." in host
    return ip.is_global


def _sniff_mime(data: bytes, header: str) -> str:
    header = (header or "").split(";")[0].strip().lower()
    if header in SUPPORTED_MIME:
        return header
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


async def _refuse_unsafe_request(request: httpx.Request) -> None:
    """Runs for every hop, redirects included, so a redirect can't point the server at an internal address."""
    if not is_safe_public_url(str(request.url)):
        raise httpx.RequestError(f"refused non-public URL {request.url.host}", request=request)


async def _download(client: httpx.AsyncClient, url: str, max_bytes: int) -> ListingImage | None:
    if not is_safe_public_url(url):
        return None
    try:
        async with client.stream("GET", url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"}) as resp:
            if resp.status_code != 200 or not is_safe_public_url(str(resp.url)):
                return None
            declared = int(resp.headers.get("content-length") or 0)
            if declared > max_bytes:
                return None
            chunks: list[bytes] = []
            size = 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    return None
                chunks.append(chunk)
            data = b"".join(chunks)
            mime = _sniff_mime(data, resp.headers.get("content-type", ""))
            if not mime or len(data) < 512:
                return None
            return ListingImage(url=url, data=data, mime_type=mime)
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("Image download failed for %s: %s", url[:80], exc)
        return None


async def find_og_image(client: httpx.AsyncClient, page_url: str) -> str:
    """The listing page's own preview photo (og:image), for marketplace listings only."""
    host = (urlparse(page_url).hostname or "").lower()
    if not is_safe_public_url(page_url) or not any(host == h or host.endswith("." + h) for h in OG_IMAGE_HOSTS):
        return ""
    try:
        resp = await client.get(page_url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-GB,en;q=0.9"})
    except httpx.HTTPError:
        return ""
    if resp.status_code != 200:
        return ""
    head = resp.text[:200_000]
    match = OG_IMAGE_RE.search(head) or OG_IMAGE_RE_REV.search(head)
    return urljoin(str(resp.url), match.group(1).replace("&amp;", "&")) if match else ""


async def fetch_listing_images(
    image_urls: list[str],
    *,
    buy_url: str = "",
    max_images: int = 4,
    max_mb: float = 6.0,
    http_client: httpx.AsyncClient | None = None,
) -> list[ListingImage]:
    """Download up to max_images listing photos; falls back to the marketplace page's og:image."""
    if max_images <= 0:
        return []
    owns = http_client is None
    client = http_client or httpx.AsyncClient(
        timeout=8.0, follow_redirects=True, event_hooks={"request": [_refuse_unsafe_request]}
    )
    max_bytes = int(max_mb * 1024 * 1024)
    try:
        urls = [u for u in image_urls if is_safe_public_url(u)][: max_images + 2]
        if not urls and buy_url:
            og = await find_og_image(client, buy_url)
            if og:
                urls = [og]
        results = await asyncio.gather(*(_download(client, u, max_bytes) for u in urls))
        return [r for r in results if r is not None][:max_images]
    finally:
        if owns:
            await client.aclose()

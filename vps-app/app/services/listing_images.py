"""Download a lead's listing photos so the vision model can identify the items (not just read the title)."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from app.services.safe_web import host_of, is_safe_public_url, read_page, safe_client

logger = logging.getLogger("resell-intel.images")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SUPPORTED_MIME = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif", "image/gif"}
# Marketplace listing pages whose og:image is the seller's own photo (worth fetching when Discord had none)
OG_IMAGE_HOSTS = ("vinted.co.uk", "vinted.com", "ebay.co.uk", "ebay.com", "depop.com", "facebook.com")
OG_IMAGE_RE = re.compile(
    r'<meta\s[^<>]{0,300}?(?:property|name)=["\'](?:og:image|twitter:image)(?::secure_url)?["\'][^<>]{0,300}?content=["\']([^"\']{1,2000})', re.I
)
OG_IMAGE_RE_REV = re.compile(
    r'<meta\s[^<>]{0,300}?content=["\']([^"\'<>]{1,2000})["\'][^<>]{0,300}?(?:property|name)=["\'](?:og:image|twitter:image)["\']', re.I
)


@dataclass
class ListingImage:
    url: str
    data: bytes
    mime_type: str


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


async def _download(client: httpx.AsyncClient, url: str, max_bytes: int) -> ListingImage | None:
    if not is_safe_public_url(url):
        return None
    try:
        page = await read_page(client, url, {"User-Agent": USER_AGENT, "Accept": "image/*"}, max_bytes=max_bytes)
    except httpx.HTTPError as exc:
        logger.debug("Image download failed for %s: %s", url[:80], exc)
        return None
    if page.status_code != 200 or page.cut or not is_safe_public_url(page.url):
        return None
    mime = _sniff_mime(page.data, page.content_type)
    if not mime or len(page.data) < 512:
        return None
    return ListingImage(url=url, data=page.data, mime_type=mime)


async def find_og_image(client: httpx.AsyncClient, page_url: str) -> str:
    """The listing page's own preview photo (og:image), for marketplace listings only."""
    host = host_of(page_url)
    if not is_safe_public_url(page_url) or not any(host == h or host.endswith("." + h) for h in OG_IMAGE_HOSTS):
        return ""
    try:
        page = await read_page(client, page_url, {"User-Agent": USER_AGENT, "Accept-Language": "en-GB,en;q=0.9"})
    except httpx.HTTPError:
        return ""
    if page.status_code != 200:
        return ""
    head = page.text[:200_000]
    match = OG_IMAGE_RE.search(head) or OG_IMAGE_RE_REV.search(head)
    try:
        return urljoin(page.url, match.group(1).replace("&amp;", "&")) if match else ""
    except ValueError:
        return ""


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
    client = http_client or safe_client(8.0)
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

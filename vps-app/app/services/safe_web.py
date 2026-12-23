"""Opening web pages whose address came from a stranger: a post, a shop's page that redirects, an AI's answer.

Three rules, in one place, for every such request:

* Public places only. https, a real domain name (never a bare name such as "ntfy", which is another container here, nor a
  private IP address), and every redirect is checked again. An http address is asked for over https instead.
* Never more than ``max_bytes`` of the page, counted after unpacking: 700 kB can unpack to 700 MB.
* Never longer than ``seconds`` for the whole page. httpx's own timeout counts for each read, so a page that sends one byte
  every few seconds would go on for ever.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import zlib
from dataclasses import dataclass, field
from functools import cached_property
from urllib.parse import SplitResult, urlsplit

import httpx

MAX_PAGE_BYTES = 1_000_000
MAX_PAGE_SECONDS = 15.0
MAX_REDIRECTS = 6
_INTERNAL = (".local", ".internal", ".lan", ".localhost", ".home", ".arpa")
# Only the alphabets pages are really written in: Python also has "alphabets" such as punycode that take minutes on a big page
_CHARSET_RE = re.compile(r"(?:utf-?(?:8|16)(?:-?[lb]e)?|(?:us-)?ascii|latin-?1|iso-?8859-\d{1,2}|(?:windows|cp)-?125\d)", re.IGNORECASE)
_NOTHING = urlsplit("")


def split_url(url: str | None) -> SplitResult:
    """urlsplit that never raises: an impossible address ("https://[x/p", a port of "abc") has no parts at all."""
    try:
        parts = urlsplit((url or "").strip())
        _ = parts.port, parts.hostname
        return parts
    except ValueError:
        return _NOTHING


def host_of(url: str | None) -> str:
    return (split_url(url).hostname or "").lower()


def public_name(host: str) -> bool:
    """A name on the internet: not an IP address, not a name that only means something on this server's own network."""
    host = (host or "").lower().rstrip(".")
    if "." not in host or host.endswith(_INTERNAL):
        return False
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False
    except ValueError:
        return not host.rsplit(".", 1)[-1].isdigit()  # "127.1" and "0x7f.1" are addresses too


def is_safe_public_url(url: str) -> bool:
    """https only, and never an IP literal in a private range or a bare internal hostname (e.g. "ntfy")."""
    parts = split_url(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return False
    host = parts.hostname.lower().rstrip(".")
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return public_name(host)


async def refuse_unsafe_request(request: httpx.Request) -> None:
    """Runs for every hop, redirects included, so a redirect can't point the server at an internal address."""
    if request.url.scheme == "http" and request.url.port in (None, 80):
        request.url = request.url.copy_with(scheme="https", port=None)
    if not is_safe_public_url(str(request.url)):
        raise httpx.RequestError(f"refused non-public URL {request.url.host}", request=request)


def safe_client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, follow_redirects=True, max_redirects=MAX_REDIRECTS,
                             event_hooks={"request": [refuse_unsafe_request]})


@dataclass
class Page:
    status_code: int
    url: str
    data: bytes = b""
    headers: httpx.Headers = field(default_factory=httpx.Headers)
    cut: bool = False  # there was more than max_bytes

    @property
    def content_type(self) -> str:
        return (self.headers.get("content-type") or "").lower()

    @cached_property
    def text(self) -> str:
        m = re.search(r"charset=[\"']?([\w-]{1,30})", self.content_type)
        charset = m.group(1) if m and _CHARSET_RE.fullmatch(m.group(1)) else "utf-8"
        try:
            return self.data.decode(charset, errors="replace")
        except LookupError:
            return self.data.decode("utf-8", errors="replace")

    def json(self):
        try:
            return json.loads(self.text)
        except RecursionError as exc:
            raise ValueError("nested too deeply") from exc


async def _body(resp: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    """The first max_bytes of the page, unpacked here so that a small answer can't grow into a huge one."""
    if resp.is_stream_consumed or resp.is_closed:  # a test's ready-made answer
        return resp.content[:max_bytes], len(resp.content) > max_bytes
    packed = (resp.headers.get("content-encoding") or "identity").strip().lower()
    unpack = None
    if packed in ("gzip", "x-gzip", "deflate"):
        unpack = zlib.decompressobj(zlib.MAX_WBITS | 32)  # reads the gzip or the zlib header, whichever is there
    elif packed not in ("", "identity"):
        raise httpx.DecodingError(f"packed as {packed[:20]}, which was not asked for", request=resp.request)
    out = bytearray()
    async for chunk in resp.aiter_raw():
        if unpack is not None:
            try:
                chunk = unpack.decompress(chunk, max_bytes + 1 - len(out))
            except zlib.error as exc:
                raise httpx.DecodingError("the page is damaged", request=resp.request) from exc
        out += chunk
        if len(out) > max_bytes:
            return bytes(out[:max_bytes]), True
    return bytes(out), False


async def read_page(client: httpx.AsyncClient, url: str, headers: dict[str, str] | None = None, *,
                    max_bytes: int = MAX_PAGE_BYTES, seconds: float = MAX_PAGE_SECONDS) -> Page:
    """Open one page by the three rules above. Every way it can go wrong is an httpx.HTTPError.

    ``client`` should come from safe_client(), which checks the redirects; the address itself is checked here."""
    parts = split_url(url)
    if not (public_name(parts.hostname or "") and parts.scheme in ("http", "https")):
        raise httpx.RequestError("not a public web address")

    async def _read() -> Page:
        async with client.stream("GET", url, headers={"Accept-Encoding": "gzip", **(headers or {})}) as resp:
            page = Page(resp.status_code, str(resp.url), headers=resp.headers)
            if resp.status_code == 200:
                page.data, page.cut = await _body(resp, max_bytes)
            return page

    try:
        return await asyncio.wait_for(_read(), seconds)
    except TimeoutError as exc:
        raise httpx.ReadTimeout("too slow") from exc
    except (httpx.InvalidURL, httpx.StreamError, ValueError) as exc:
        raise httpx.RequestError(f"{type(exc).__name__}: {exc}"[:200]) from exc

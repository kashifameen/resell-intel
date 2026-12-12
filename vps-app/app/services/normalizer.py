"""Lead normalization, non-product chatter filtering, and 24-hour deduplication."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import SeenLead
from app.schemas import IngestPayload, NormalizedLead

URL_REGEX = re.compile(r"https?://[^\s<>()\[\]\"']+", re.IGNORECASE)
PRICE_REGEX = re.compile(r"(?:£\s*\d+(?:[.,]\d{1,2})?|\b\d+(?:[.,]\d{1,2})?\s*gbp\b)", re.IGNORECASE)
SKU_OR_DEAL_KEYWORDS = re.compile(
    r"\b(sku|pid|asin|ean|upc|rrp|price|restock|in\s+stock|live\s+now|checkout|atc|add\s+to\s+cart|retail|resell|profit|roi|drop|release|discount|clearance|price\s+error|code)\b",
    re.IGNORECASE,
)

TRACKING_QUERY_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "ref",
    "ref_",
    "tag",
    "affiliate",
    "affid",
    "clickid",
    "mc_cid",
    "mc_eid",
    "igshid",
}

NON_PRODUCT_DOMAINS = {
    "discord.com",
    "discordapp.com",
    "cdn.discordapp.com",
    "media.discordapp.net",
    "tenor.com",
    "giphy.com",
}


def canonicalize_url(raw_url: str) -> str:
    """Strip trailing punctuation and tracking query parameters for reliable deduplication."""
    cleaned = raw_url.strip().rstrip(".,);]>\"'")
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return cleaned

    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    filtered_query.sort()
    normalized_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower() or "https",
            host,
            normalized_path,
            "",
            urlencode(filtered_query),
            "",
        )
    )


def _is_product_url(url: str) -> bool:
    try:
        host = (urlparse(url).netloc or "").lower()
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    return bool(host) and host not in NON_PRODUCT_DOMAINS


def flatten_payload(payload: IngestPayload) -> tuple[str, list[str]]:
    """Combine message content and all embed fields into a unified text block and URL list."""
    sections: list[str] = []
    raw_urls: list[str] = []

    if payload.content and payload.content.strip():
        sections.append(payload.content.strip())
        raw_urls.extend(URL_REGEX.findall(payload.content))

    for idx, embed in enumerate(payload.embeds, start=1):
        embed_lines: list[str] = []
        if embed.author_name:
            embed_lines.append(f"Author: {embed.author_name}")
        if embed.title:
            embed_lines.append(f"Title: {embed.title}")
        if embed.url:
            embed_lines.append(f"URL: {embed.url}")
            raw_urls.append(embed.url)
        if embed.description:
            embed_lines.append(f"Description: {embed.description}")
            raw_urls.extend(URL_REGEX.findall(embed.description))
        for field in embed.fields:
            if field.name or field.value:
                embed_lines.append(f"{field.name}: {field.value}".strip(": "))
                raw_urls.extend(URL_REGEX.findall(field.value))
        if embed.footer_text:
            embed_lines.append(f"Footer: {embed.footer_text}")

        if embed_lines:
            sections.append(f"[Embed {idx}]\n" + "\n".join(embed_lines))

    unified_text = "\n\n".join(sections).strip()

    seen_urls: set[str] = set()
    product_urls: list[str] = []
    for u in raw_urls:
        canon = canonicalize_url(u)
        if _is_product_url(canon) and canon not in seen_urls:
            seen_urls.add(canon)
            product_urls.append(canon)

    return unified_text, product_urls


def is_likely_chatter(unified_text: str, urls: list[str], has_embeds: bool) -> bool:
    """Quick deterministic filter to discard obvious conversational chatter before calling Gemini."""
    if not unified_text:
        return True

    has_price = bool(PRICE_REGEX.search(unified_text))
    has_keywords = bool(SKU_OR_DEAL_KEYWORDS.search(unified_text))

    # Rich monitor embeds or product URLs always pass to analysis
    if urls:
        return False
    if has_embeds and (has_price or has_keywords or len(unified_text) >= 40):
        return False

    # Plain chat messages must have both a price/deal signal or reasonable product detail
    if has_price and has_keywords:
        return False
    if has_price and len(unified_text) >= 25:
        return False

    return True


def build_dedup_key(unified_text: str, urls: list[str]) -> tuple[str, str | None, str]:
    """Build a stable SHA-256 deduplication hash from canonical product URL or normalized text."""
    if urls:
        canonical_url = urls[0]
        fingerprint = f"url:{canonical_url}"
    else:
        canonical_url = None
        compact = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9£.\s]", " ", unified_text.lower())).strip()
        fingerprint = f"text:{compact[:180]}"

    dedup_hash = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
    return dedup_hash, canonical_url, fingerprint[:255]


EXCLUDED_DOMAINS = {
    "ticketmaster.co.uk",
    "ticketmaster.com",
    "axs.com",
    "seetickets.com",
    "livenation.co.uk",
    "stubhub.co.uk",
    "viagogo.co.uk",
    "gigsandtours.com",
    "eventim.co.uk",
    "dice.fm",
    "stockx.com",
    "goat.com",
    "footpatrol.com",
    "size.co.uk",
    "offspring.co.uk",
    "kickgame.co.uk",
}

EXCLUDED_TEXT_REGEX = re.compile(
    r"\b(presale\s+code|ticketmaster|seetickets|tour\s+tickets|concert\s+tickets|show\s+tickets|air\s+jordan\s+\d|nike\s+dunk|air\s+max|vapormax|yeezy|snkrs\s+drop|hoka\s+|saucony\s+|football\s+boots|running\s+shoes|used\s+shoes|trainers\s+size|footwear)\b",
    re.IGNORECASE,
)

CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "trading_cards": ("🃏", "Trading Cards"),
    "clothes": ("🧥", "Clothes & Fashion"),
    "lego_toys": ("🧱", "LEGO & Toys"),
    "retail_tech": ("🏷️", "Retail & Tech"),
    "other": ("📦", "Other Flips"),
}


def classify_deal_category(
    channel_name: str,
    title: str = "",
    buy_url: str = "",
    llm_category: str = "",
) -> tuple[str, str]:
    """Return (category, source_platform) for a deal."""
    ch = (channel_name or "").lower()
    txt = f"{ch} {(title or '').lower()}"
    url_l = (buy_url or "").lower()

    source_platform = "vinted" if ("vinted.co.uk" in url_l or "vinted.com" in url_l or "vinted" in ch) else "retail"

    if any(k in txt for k in ("tcg", "pokemon", "pokémon", "yu-gi-oh", "yugioh", "magic the gathering", "psa 10", "psa 9", "holo", "booster", "trading card", "topps", "panini")):
        return "trading_cards", source_platform
    if any(k in txt for k in ("lego", "minifig", "playmobil", "funko", "hot wheels", "smyths", "squishmallow", "jellycat")):
        return "lego_toys", source_platform
    if any(k in txt for k in ("outerwear", "ralph lauren", "jacket", "coat", "hoodie", "fleece", "jumper", "polo", "north face", "patagonia", "arcteryx", "arc'teryx", "carhartt", "stone island", "pyjamas", "clothing", "vest", "gilet")):
        return "clothes", source_platform
    if llm_category in CATEGORY_LABELS:
        return llm_category, source_platform
    if any(k in txt for k in ("discount", "argos", "currys", "john lewis", "amazon", "asda", "sony", "nintendo", "playstation", "xbox", "dyson", "ninja", "apple", "samsung", "lego", "tech")):
        return "retail_tech", source_platform
    return "retail_tech" if source_platform == "retail" else "other", source_platform


def is_excluded_category(unified_text: str, urls: list[str]) -> bool:
    """Filter out show/event tickets and footwear leads."""
    for u in urls:
        try:
            host = (urlparse(u).netloc or "").lower()
        except ValueError:
            continue
        if host.startswith("www."):
            host = host[4:]
        if host in EXCLUDED_DOMAINS or "/snkrs" in u.lower():
            return True
    if EXCLUDED_TEXT_REGEX.search(unified_text):
        return True
    return False


def normalize_ingest_payload(payload: IngestPayload) -> tuple[NormalizedLead | None, str | None]:
    """Normalize payload and return (NormalizedLead, None) or (None, ignore_reason)."""
    unified_text, urls = flatten_payload(payload)
    if is_excluded_category(unified_text, urls):
        return None, "excluded_category"
    if is_likely_chatter(unified_text, urls, has_embeds=bool(payload.embeds)):
        return None, "non_product_chatter"

    dedup_hash, canonical_url, fingerprint = build_dedup_key(unified_text, urls)
    lead = NormalizedLead(
        guild_name=payload.guild_name,
        channel_name=payload.channel_name,
        channel_id=payload.channel_id,
        timestamp=payload.timestamp or datetime.now(timezone.utc).isoformat(),
        unified_text=unified_text,
        urls=urls,
        canonical_url=canonical_url,
        dedup_hash=dedup_hash,
        item_fingerprint=fingerprint,
    )
    return lead, None


def is_duplicate_within_24h(db: Session, dedup_hash: str) -> bool:
    """Return True if an identical dedup_hash was recorded in the last 24 hours."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    # Opportunistic cleanup of expired entries older than 48h
    prune_cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
    db.execute(delete(SeenLead).where(SeenLead.created_at < prune_cutoff))

    existing = db.execute(
        select(SeenLead.id).where(
            SeenLead.dedup_hash == dedup_hash,
            SeenLead.created_at >= cutoff,
        ).limit(1)
    ).scalar_one_or_none()
    return existing is not None


def record_seen_lead(db: Session, lead: NormalizedLead) -> SeenLead:
    """Persist a SeenLead entry for 24-hour deduplication."""
    entry = SeenLead(
        dedup_hash=lead.dedup_hash,
        canonical_url=lead.canonical_url,
        item_fingerprint=lead.item_fingerprint,
        channel_name=lead.channel_name,
    )
    db.add(entry)
    db.commit()
    return entry

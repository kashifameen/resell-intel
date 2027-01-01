"""Parse multi-product Argos in-store stock checker posts (Fix 4, 1 Jan 2027).

Argos stock checker posts (e.g. #argos-instore-stock-checker, #argos-instore) often list
multiple SKUs in one message with no price (e.g. "Xbox X25 Console | M1 | SKU: 9949911" and
"Nintendo Switch Zelda Anniversary | M1 | SKU: 9720185").

This module splits each product into its own IngestPayload, looks up the last known shop price
for that SKU or product, and preserves the shops/stores with stock in the listing text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Deal
from app.schemas import IngestPayload
from app.services.same_item import is_same_item
from app.schemas import SoldCompItem

_ARGOS_INSTORE_CH_RE = re.compile(r"\bargos\b.*\bin-?store\b|\bin-?store\b.*\bargos\b", re.IGNORECASE)
_SKU_RE = re.compile(r"\b(?:SKU|Cat(?:alogue)?(?:\s+No\.?)?|Code)\s*[:#-]?\s*(\d{6,7})\b", re.IGNORECASE)
_ARGOS_URL_SKU_RE = re.compile(r"argos\.co\.uk/product/(\d{6,7})\b", re.IGNORECASE)
_PIPE_HEADER_RE = re.compile(
    r"^(?P<title>[^|\n]{3,140}?)\s*\|\s*(?P<meta>[^\n]*\bSKU\s*[:#-]?\s*(?P<sku>\d{6,7})[^\n]*)$",
    re.IGNORECASE,
)
_STORE_FIELD_RE = re.compile(r"\b(?:store|stores|shop|shops|stock|location|locations|branch|branches|available|postcode)\b", re.IGNORECASE)
_PRICE_RE = re.compile(r"£\s*\d+(?:\.\d{1,2})?")


@dataclass
class ArgosStockItem:
    title: str
    sku: str
    url: str
    stores: list[str]
    raw_text: str


def is_argos_instore_channel(channel_name: str) -> bool:
    return bool(_ARGOS_INSTORE_CH_RE.search((channel_name or "").replace("-", " ").replace("_", " ")))


def _clean_title(raw: str) -> str:
    # Strip trailing "| M1 | SKU: 9949911" metadata from Argos stock headers
    t = re.sub(r"\s*\|\s*(?:[A-Z]{1,2}\d{1,2}[A-Z]?\s*\|\s*)?SKU\s*[:#-]?\s*\d{6,7}.*$", "", raw or "", flags=re.IGNORECASE)
    t = re.sub(r"\s*\|\s*SKU\s*[:#-]?\s*\d{6,7}.*$", "", t, flags=re.IGNORECASE)
    return " ".join(t.split()).strip(" -|•")


def extract_argos_items(payload: IngestPayload) -> list[ArgosStockItem]:
    """Extract one ArgosStockItem per product from an Argos in-store stock post."""
    items: list[ArgosStockItem] = []

    # 1. Structured embeds: each embed may represent one SKU (or contain multiple pipe-SKU lines)
    for emb in payload.embeds or []:
        title_raw = (emb.get("title") or "").strip() if isinstance(emb, dict) else (getattr(emb, "title", "") or "").strip()
        desc_raw = (emb.get("description") or "").strip() if isinstance(emb, dict) else (getattr(emb, "description", "") or "").strip()
        url_raw = (emb.get("url") or "").strip() if isinstance(emb, dict) else (getattr(emb, "url", "") or "").strip()
        fields = (emb.get("fields") or []) if isinstance(emb, dict) else (getattr(emb, "fields", None) or [])

        stores: list[str] = []
        field_lines: list[str] = []
        for f in fields:
            fname = (f.get("name") or "") if isinstance(f, dict) else (getattr(f, "name", "") or "")
            fval = (f.get("value") or "") if isinstance(f, dict) else (getattr(f, "value", "") or "")
            if fname or fval:
                field_lines.append(f"{fname}: {fval}")
            if _STORE_FIELD_RE.search(fname) and fval.strip():
                stores.append(fval.strip())

        blob = "\n".join(p for p in (title_raw, desc_raw, *field_lines) if p)
        if _PRICE_RE.search(blob):
            continue  # already has a price — normal pipeline handles it

        # Check if multiple products are listed inside one embed description/title
        line_matches = [m for line in blob.splitlines() if (m := _PIPE_HEADER_RE.match(line.strip()))]
        if len(line_matches) >= 2:
            for m in line_matches:
                sku = m.group("sku")
                title = _clean_title(m.group("title"))
                if title:
                    items.append(
                        ArgosStockItem(
                            title=title,
                            sku=sku,
                            url=f"https://www.argos.co.uk/product/{sku}",
                            stores=list(stores),
                            raw_text=m.group(0),
                        )
                    )
            continue

        sku_m = _SKU_RE.search(blob) or _ARGOS_URL_SKU_RE.search(url_raw or blob)
        sku = sku_m.group(1) if sku_m else ""
        title = _clean_title(title_raw)
        if title and sku:
            if not stores and desc_raw:
                # Extract store/branch lines from description if no explicit Store field
                for ln in desc_raw.splitlines():
                    ln = ln.strip(" -•*")
                    if ln and not _SKU_RE.search(ln) and not ln.lower().startswith("http"):
                        stores.append(ln)
            items.append(
                ArgosStockItem(
                    title=title,
                    sku=sku,
                    url=url_raw if "argos.co.uk/product/" in url_raw.lower() else f"https://www.argos.co.uk/product/{sku}",
                    stores=stores[:8],
                    raw_text=blob,
                )
            )

    # 2. Plain content lines (e.g. two products posted in content without embeds)
    content = (payload.content or "").strip()
    if content and not items and not _PRICE_RE.search(content):
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        current: ArgosStockItem | None = None
        for ln in lines:
            if m := _PIPE_HEADER_RE.match(ln):
                if current is not None:
                    items.append(current)
                sku = m.group("sku")
                current = ArgosStockItem(
                    title=_clean_title(m.group("title")),
                    sku=sku,
                    url=f"https://www.argos.co.uk/product/{sku}",
                    stores=[],
                    raw_text=ln,
                )
            elif current is not None and not ln.lower().startswith("http"):
                current.stores.append(ln.strip(" -•*"))
                current.raw_text += "\n" + ln
        if current is not None:
            items.append(current)

    return items


def last_known_shop_price(
    session_factory: sessionmaker[Session],
    sku: str,
    title: str,
    price_history: Any = None,
) -> float | None:
    """Return the last known UK shop price for this Argos SKU or product title, or None."""
    sku = (sku or "").strip()
    if session_factory is not None:
        with session_factory() as db:
            # 1. Exact SKU or Argos product URL match (newest first)
            if sku:
                row = db.execute(
                    select(Deal.buy_price_gbp)
                    .where(
                        Deal.buy_price_gbp > 0,
                        (Deal.sku == sku) | Deal.buy_url.ilike(f"%/product/{sku}%"),
                    )
                    .order_by(desc(Deal.ingested_at))
                    .limit(1)
                ).scalar_one_or_none()
                if row and float(row) > 0:
                    return round(float(row), 2)

            # 2. Recent Deal matching the same product title
            if title:
                recent = db.execute(
                    select(Deal.title, Deal.buy_price_gbp)
                    .where(Deal.buy_price_gbp > 0)
                    .order_by(desc(Deal.ingested_at))
                    .limit(300)
                ).all()
                probe = SoldCompItem(price_gbp=1.0, title=title)
                for d_title, d_price in recent:
                    if d_title and is_same_item(d_title, probe):
                        return round(float(d_price), 2)

    # 3. Fallback to PriceHistory observations for other UK shops
    if price_history is not None and title:
        try:
            asks = price_history.asks(title, "")
            prices = [float(a["price"]) for a in asks if a.get("price") and float(a["price"]) > 0]
            if prices:
                return round(min(prices), 2)
        except Exception:
            pass
    return None


def split_argos_stock_payload(
    payload: IngestPayload,
    session_factory: sessionmaker[Session],
    price_history: Any = None,
) -> list[IngestPayload]:
    """Split a no-price Argos in-store stock post into priced per-product payloads with store stock shown."""
    if not is_argos_instore_channel(payload.channel_name):
        return []
    items = extract_argos_items(payload)
    if not items:
        return []
    out: list[IngestPayload] = []
    for idx, item in enumerate(items):
        price = last_known_shop_price(session_factory, item.sku, item.title, price_history=price_history)
        if price is None or price <= 0:
            continue
        stores_text = ", ".join(s for s in item.stores if s)[:300]
        fields = [
            {"name": "Price", "value": f"£{price:.2f}"},
            {"name": "Retailer", "value": "Argos"},
            {"name": "SKU", "value": item.sku},
        ]
        if stores_text:
            fields.append({"name": "Shops with stock", "value": stores_text})
        desc = f"Argos in-store stock (last known shop price £{price:.2f})."
        if stores_text:
            desc += f"\nShops with stock: {stores_text}"
        data = payload.model_dump()
        data.update(
            {
                "message_id": f"{payload.message_id}:argos:{item.sku or idx}",
                "content": "",
                "embeds": [
                    {
                        "title": item.title,
                        "url": item.url,
                        "description": desc,
                        "fields": fields,
                    }
                ],
            }
        )
        out.append(IngestPayload(**data))
    return out

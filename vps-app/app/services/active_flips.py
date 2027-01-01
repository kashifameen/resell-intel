"""Track products posted in the staff's #active-flips channel (Fix 5, 1 Jan 2027).

When a product is listed on #active-flips, restocks of that product in other channels
(e.g. #xbox-online) go ahead of ordinary posts for a search instead of being held back
as searches_kept_for_winners — without raising any daily cap or touching the 60% reserve.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Iterable

from app.schemas import SoldCompItem
from app.services.same_item import is_same_item

logger = logging.getLogger("resell-intel.active-flips")

KEEP_DAYS = 30
MAX_ENTRIES = 250
_ACTIVE_FLIPS_CH_RE = re.compile(r"\bactive[\s_-]*flips?\b", re.IGNORECASE)
_EMBED_TITLE_RE = re.compile(r"^\s*Title:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*(?:[-•*▸►]|\d+[.)])\s+(.+)$")
_RESTOCK_RE = re.compile(r"\b(?:restock(?:ed|s)?|back\s+in\s+stock|in\s+stock|live\s+now)\b", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOP = frozenset({
    "the", "and", "for", "with", "edition", "console", "uk", "gb", "eu", "new", "brand",
    "official", "limited", "special", "pack", "set", "box", "bundle", "in", "of", "at", "to", "a",
})


def is_active_flips_channel(channel_name: str) -> bool:
    plain = re.sub(r"[^\w\s-]", " ", (channel_name or "").lower())
    return bool(_ACTIVE_FLIPS_CH_RE.search(plain))


def is_restock_post(text: str, channel_name: str = "") -> bool:
    return bool(_RESTOCK_RE.search(text or "") or re.search(r"\brestock", channel_name or "", re.IGNORECASE))


def _clean_entry(line: str) -> str:
    s = re.sub(r"https?://\S+", " ", line or "")
    s = re.sub(r"[*_`~]+", "", s)
    s = re.sub(r"\s*[-–|]\s*(?:£\s*\d[\d.,]*|retail|resell|rrp|price).*$", "", s, flags=re.IGNORECASE)
    return " ".join(s.split()).strip(" -:|•")


def _extract_titles(text: str) -> list[str]:
    out: list[str] = []
    for m in _EMBED_TITLE_RE.finditer(text or ""):
        t = _clean_entry(m.group(1))
        if len(t) >= 6:
            out.append(t)
    for raw in (text or "").splitlines():
        ln = raw.strip()
        if not ln or ln.lower().startswith(("[embed", "url:", "price:", "retail:", "resell:", "footer:", "author:", "http")):
            continue
        m = _BULLET_RE.match(ln)
        cand = _clean_entry(m.group(1) if m else ln)
        if len(cand) >= 8 and len(_TOKEN_RE.findall(cand.lower())) >= 3:
            out.append(cand)
    # Deduplicate preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for t in out:
        k = t.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(t[:200])
    return uniq[:25]


def _distinctive_tokens(title: str) -> set[str]:
    return {w for w in _TOKEN_RE.findall((title or "").lower()) if len(w) >= 2 and w not in _STOP}


class ActiveFlips:
    """Rolling 30-day list of product titles posted in the staff's #active-flips channel."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._entries: list[dict] = self._load()

    def hear(self, channel_name: str, text: str, urls: Iterable[str] | None = None) -> int:
        if not is_active_flips_channel(channel_name):
            return 0
        titles = _extract_titles(text)
        if not titles:
            return 0
        now = time.time()
        added = 0
        with self._lock:
            self._prune_locked(now)
            by_key = {e["title"].lower(): e for e in self._entries}
            for title in titles:
                key = title.lower()
                if key in by_key:
                    by_key[key]["at"] = now
                else:
                    entry = {"title": title, "at": now}
                    self._entries.append(entry)
                    by_key[key] = entry
                    added += 1
            if len(self._entries) > MAX_ENTRIES:
                self._entries.sort(key=lambda e: e["at"], reverse=True)
                self._entries = self._entries[:MAX_ENTRIES]
            self._save_locked()
        return added

    def matches(self, title: str, text: str = "", channel_name: str = "") -> bool:
        """True if this title matches a product currently on #active-flips."""
        t = (title or "").strip()
        if len(t) < 6:
            return False
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            entries = [e["title"] for e in self._entries]
        if not entries:
            return False
        probe = SoldCompItem(price_gbp=1.0, title=t)
        t_toks = _distinctive_tokens(t)
        for entry in entries:
            if is_same_item(entry, probe):
                return True
            e_toks = _distinctive_tokens(entry)
            if len(e_toks) >= 3 and len(e_toks & t_toks) >= max(3, int(len(e_toks) * 0.75)):
                return True
        return False

    def _prune_locked(self, now: float) -> None:
        cutoff = now - KEEP_DAYS * 86400
        self._entries = [e for e in self._entries if float(e.get("at", 0)) >= cutoff]

    def _load(self) -> list[dict]:
        if self.path is None:
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [e for e in data if isinstance(e, dict) and e.get("title")]
        except (OSError, ValueError, TypeError):
            pass
        return []

    def _save_locked(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".part")
            tmp.write_text(json.dumps(self._entries), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.debug("Could not save active_flips.json: %s", exc)

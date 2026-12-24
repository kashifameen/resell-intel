"""Forms that were sent already: the answer each one-time token got, so that a double tap adds nothing twice.

Only a fingerprint of what was typed is kept, never the text: a form can be a megabyte, and every account may send them.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass
from weakref import WeakValueDictionary

from fastapi import Response

KEPT_SECONDS, EACH_USER, IN_ALL, MAX_BYTES = 3600, 50, 2000, 4_000_000


@dataclass
class _Sent:
    at: float
    fields: bytes
    status: int
    headers: dict[str, str]
    body: bytes


def fingerprint(fields) -> bytes:
    digest = hashlib.sha256()
    for name, value in fields:
        for part in (str(name).encode("utf-8", "replace"), str(value).encode("utf-8", "replace")):
            digest.update(len(part).to_bytes(8, "big") + part)
    return digest.digest()


class SentForms:
    def __init__(self) -> None:
        self._sent: OrderedDict[tuple[int, str, str], _Sent] = OrderedDict()  # oldest first
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._bytes = 0

    def __len__(self) -> int:
        return len(self._sent)

    def lock(self, user_id: int) -> asyncio.Lock:
        """One form of a user at a time: the second tap waits until the first one is saved."""
        lock = self._locks.get(user_id)
        if lock is None:
            lock = self._locks[user_id] = asyncio.Lock()
        return lock

    def _drop(self, key: tuple[int, str, str]) -> None:
        self._bytes -= len(self._sent.pop(key).body)

    def get(self, key: tuple[int, str, str]) -> _Sent | None:
        now = time.monotonic()
        while self._sent and now - next(iter(self._sent.values())).at >= KEPT_SECONDS:
            self._drop(next(iter(self._sent)))
        return self._sent.get(key)

    def keep(self, key: tuple[int, str, str], fields: bytes, answer: Response) -> None:
        body = bytes(getattr(answer, "body", b"") or b"")
        headers = {k: v for k, v in answer.headers.items() if k.lower() not in ("content-length", "set-cookie")}
        if key in self._sent:
            self._drop(key)
        self._sent[key] = _Sent(time.monotonic(), fields, answer.status_code, headers, body)
        self._bytes += len(body)
        if Counter(user for user, _, _ in self._sent)[key[0]] > EACH_USER:
            self._drop(next(k for k in self._sent if k[0] == key[0]))
        while len(self._sent) > IN_ALL or self._bytes > MAX_BYTES and len(self._sent) > 1:
            self._drop(next(iter(self._sent)))

    @staticmethod
    def answer(sent: _Sent) -> Response:
        return Response(content=sent.body, status_code=sent.status, headers=sent.headers)

"""The encrypted file a backup is kept in.

AES-256-GCM in pieces of 1 MB, so a large database never has to fit in memory. The key comes from a passphrase (scrypt).
Each piece is numbered and the last one says that it is the last, so a file that was cut short, changed, or put together
from two others does not open."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"RESELL-INTEL-BACKUP-1\n"
PIECE = 1024 * 1024
TAG = 16
SALT, PREFIX = 16, 7


class BackupError(Exception):
    """Something the owner can act on, said in plain words."""


def _key(passphrase: str, salt: bytes) -> bytes:
    if not passphrase:
        raise BackupError("No passphrase is set (BACKUP_PASSPHRASE in .env).")
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode("utf-8"))


class SealedWriter:
    """A file to write to; what lands on disk is encrypted. Only a finished one (``close``) opens again."""

    def __init__(self, out: BinaryIO, passphrase: str) -> None:
        salt, self._prefix = secrets.token_bytes(SALT), secrets.token_bytes(PREFIX)
        self._header = MAGIC + salt + self._prefix
        self._cipher = AESGCM(_key(passphrase, salt))
        self._out, self._held, self._n, self._closed = out, bytearray(), 0, False
        out.write(self._header)

    def write(self, data: bytes) -> int:
        self._held += data
        while len(self._held) > PIECE:  # more than one: the last piece is only known at the end
            self._put(bytes(self._held[:PIECE]), last=False)
            del self._held[:PIECE]
        return len(data)

    def _put(self, piece: bytes, last: bool) -> None:
        self._out.write(self._cipher.encrypt(_nonce(self._prefix, self._n, last), piece, self._header))
        self._n += 1

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._put(bytes(self._held), last=True)
            self._held.clear()


class SealedReader:
    """Reads back what a SealedWriter wrote. Raises BackupError for a wrong passphrase or a damaged file."""

    def __init__(self, source: BinaryIO, passphrase: str) -> None:
        self._header = source.read(len(MAGIC) + SALT + PREFIX)
        if not self._header.startswith(MAGIC) or len(self._header) != len(MAGIC) + SALT + PREFIX:
            raise BackupError("This is not a backup file of this app.")
        salt = self._header[len(MAGIC):len(MAGIC) + SALT]
        self._prefix = self._header[-PREFIX:]
        self._cipher = AESGCM(_key(passphrase, salt))
        self._source, self._n, self._ready, self._ended = source, 0, b"", False
        self._next = source.read(PIECE + TAG)

    def _open_piece(self) -> None:
        piece, self._next = self._next, self._source.read(PIECE + TAG)
        self._ended = not self._next
        try:
            self._ready = self._cipher.decrypt(_nonce(self._prefix, self._n, self._ended), piece, self._header)
        except InvalidTag:
            raise BackupError("The passphrase is not the one this backup was made with, or the file is damaged." if self._n == 0
                              else "This backup file is damaged or was cut short.") from None
        self._n += 1

    def read(self, size: int = -1) -> bytes:
        out = bytearray()
        while size < 0 or len(out) < size:
            if not self._ready:
                if self._ended:
                    break
                self._open_piece()
                continue
            take = len(self._ready) if size < 0 else min(size - len(out), len(self._ready))
            out += self._ready[:take]
            self._ready = self._ready[take:]
        return bytes(out)


def _nonce(prefix: bytes, n: int, last: bool) -> bytes:
    return prefix + n.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


def sync_to_disk(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

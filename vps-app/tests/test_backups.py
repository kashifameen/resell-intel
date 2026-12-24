"""The nightly encrypted backup, its offsite copy, and putting one back."""

import asyncio
import gzip
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.backup import __main__ as command
from app.backup import archive, keep, offsite
from app.backup.sealed import PIECE, BackupError, SealedReader, SealedWriter
from app.config import Settings
from app.services.backups import Backups, passphrase_of
from tests.conftest import register_user

WORDS = "a passphrase of my own"
NIGHT = datetime(2026, 12, 24, 3, 10, tzinfo=timezone.utc)


# ---- the sealed file -----------------------------------------------------------------------------------------------------------
def seal(data: bytes, words: str = WORDS) -> bytes:
    out = io.BytesIO()
    writer = SealedWriter(out, words)
    for i in range(0, len(data), 700_001):
        writer.write(data[i:i + 700_001])
    writer.close()
    return out.getvalue()


@pytest.mark.parametrize("size", [0, 1, PIECE - 1, PIECE, PIECE + 1, 3 * PIECE])
def test_what_goes_in_comes_out(size):
    data = (b"0123456789abcdef" * (size // 16 + 1))[:size]
    sealed = seal(data)
    assert SealedReader(io.BytesIO(sealed), WORDS).read() == data
    assert len(sealed) > size and (size < 16 or data[:16] not in sealed)


def test_the_same_data_never_looks_the_same_twice():
    assert seal(b"x" * 100) != seal(b"x" * 100)


def test_a_wrong_passphrase_a_changed_byte_and_a_missing_end_are_all_noticed():
    data = bytes(range(256)) * 10_000  # three pieces
    sealed = seal(data)
    with pytest.raises(BackupError, match="passphrase"):
        SealedReader(io.BytesIO(sealed), "another one").read()
    for place in (30, 60, PIECE + 100, len(sealed) - 1):
        bad = bytearray(sealed)
        bad[place] ^= 1
        with pytest.raises(BackupError):
            SealedReader(io.BytesIO(bytes(bad)), WORDS).read()
    head = len(sealed) - (len(data) + 3 * 16)
    piece = PIECE + 16
    pieces = [sealed[head + i * piece:head + (i + 1) * piece] for i in range(3)]
    for wrong in (pieces[:2], pieces[:1], [pieces[1], pieces[0], pieces[2]], [*pieces, pieces[2]], []):
        with pytest.raises(BackupError):
            SealedReader(io.BytesIO(sealed[:head] + b"".join(wrong)), WORDS).read()
    with pytest.raises(BackupError, match="not a backup"):
        SealedReader(io.BytesIO(b"SQLite format 3\0" + b"x" * 100), WORDS)
    with pytest.raises(BackupError, match="No passphrase"):
        seal(b"x", "")


# ---- a backup and its way back -------------------------------------------------------------------------------------------------
@pytest.fixture()
def data(tmp_path) -> Path:
    folder = tmp_path / "data"
    folder.mkdir()
    with closing(sqlite3.connect(folder / archive.DB_NAME)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)")
        db.execute("CREATE TABLE ledger_entries (id INTEGER PRIMARY KEY, title TEXT)")
        db.execute("CREATE TABLE ai_usage_days (day TEXT PRIMARY KEY, calls INTEGER, cost_usd REAL)")
        db.execute("INSERT INTO users VALUES (1, 'secret@example.com')")
        db.executemany("INSERT INTO ledger_entries (title) VALUES (?)", [("LEGO 10311",), ("Pokemon ETB",)])
        db.execute("INSERT INTO ai_usage_days VALUES ('2026-12-01', 10, 1.5)")
        db.commit()
    (folder / "compsapi_usage.json").write_text('{"month": 100}')
    (folder / "bar.done").write_text("")
    (folder / "version.json").write_text('{"git_sha": "abc"}')
    (folder / "session_secret").write_text("not in a backup")
    return folder


def rows(folder: Path, what="title FROM ledger_entries ORDER BY id") -> list:
    with closing(sqlite3.connect(folder / archive.DB_NAME)) as db:
        return [r[0] for r in db.execute(f"SELECT {what}")]


def change(folder: Path, sql: str, *args) -> None:
    with closing(sqlite3.connect(folder / archive.DB_NAME)) as db:
        db.execute(sql, args)
        db.commit()


def make(folder: Path, now=NIGHT) -> Path:
    return archive.make(folder / archive.DB_NAME, folder / "backups", WORDS, now=now, git_sha="abc123")


def test_a_backup_holds_the_data_encrypted_and_only_its_owner_can_read_the_file(data):
    made = make(data)
    assert made.name == "resell-intel-20261224T031000Z.backup" and archive.made_at(made.name) == NIGHT
    assert made.stat().st_mode & 0o777 == 0o600 and made.parent.stat().st_mode & 0o777 == 0o700
    raw = made.read_bytes()
    assert b"secret@example.com" not in raw and b"SQLite" not in raw and b"LEGO" not in raw
    manifest = archive.inspect(made, WORDS)
    assert manifest["counts"] == {"users": 1, "ledger_entries": 2} and manifest["git_sha"] == "abc123"
    assert set(manifest["files"]) == {archive.DB_NAME, "compsapi_usage.json", "bar.done"}  # not the running copy's own, and no key
    assert [p.name for p in made.parent.iterdir() if p.name != ".lock"] == [made.name]  # nothing unencrypted is left lying about


def test_a_backup_made_while_the_app_writes_is_whole(data):
    with closing(sqlite3.connect(data / archive.DB_NAME)) as app:
        app.execute("INSERT INTO ledger_entries (title) VALUES ('saved, still in the -wal file')")
        app.commit()
        app.execute("INSERT INTO ledger_entries (title) VALUES ('not saved yet')")
        made = make(data)
        app.rollback()
    assert archive.inspect(made, WORDS)["counts"]["ledger_entries"] == 3


def test_a_restore_brings_back_that_day_and_moves_the_rest_aside(data):
    made = make(data)
    change(data, "DELETE FROM ledger_entries WHERE id = 1")
    change(data, "INSERT INTO ai_usage_days VALUES ('2026-12-24', 50, 2.5)")
    change(data, "UPDATE ai_usage_days SET cost_usd = 1.9 WHERE day = '2026-12-01'")
    (data / "compsapi_usage.json").write_text('{"month": 180}')
    (data / "later.done").write_text("")
    manifest, aside = archive.restore(made, data / archive.DB_NAME, WORDS, now=NIGHT + timedelta(hours=5))
    assert rows(data) == ["LEGO 10311", "Pokemon ETB"] and manifest["counts"]["ledger_entries"] == 2
    assert json.loads((data / "compsapi_usage.json").read_text()) == {"month": 180}  # searches used stay used
    assert rows(data, "cost_usd FROM ai_usage_days ORDER BY day") == [1.9, 2.5]  # and AI money spent stays spent: the $6 cap holds
    assert (data / "bar.done").exists() and not (data / "later.done").exists()  # a job done since then has to run again
    assert aside.name == "before-restore-20261224T081000Z" and aside.stat().st_mode & 0o777 == 0o700
    assert rows(aside) == ["Pokemon ETB"] and (aside / "later.done").exists()
    assert not list(data.glob(".restore-*"))


def test_a_restore_into_an_empty_folder_and_over_a_broken_database(data, tmp_path):
    made = make(data)
    new = tmp_path / "new-server" / "data"
    archive.restore(made, new / archive.DB_NAME, WORDS)
    assert rows(new) == ["LEGO 10311", "Pokemon ETB"] and json.loads((new / "compsapi_usage.json").read_text()) == {"month": 100}
    (data / archive.DB_NAME).write_bytes(b"rubbish" * 1000)
    _, aside = archive.restore(made, data / archive.DB_NAME, WORDS)
    assert rows(data) == ["LEGO 10311", "Pokemon ETB"] and (aside / archive.DB_NAME).read_bytes().startswith(b"rubbish")


def test_a_restore_that_cannot_be_right_changes_nothing(data):
    made = make(data)
    change(data, "DELETE FROM ledger_entries WHERE id = 1")
    before = {p.name: p.read_bytes() for p in data.iterdir() if p.is_file() and not p.name.endswith(("-wal", "-shm"))}
    cut = made.with_name("cut.backup")
    cut.write_bytes(made.read_bytes()[:-40])
    for path, words in ((cut, WORDS), (made, "wrong"), (data / "bar.done", WORDS)):
        with pytest.raises(BackupError):
            archive.restore(path, data / archive.DB_NAME, words)
    with closing(sqlite3.connect(data / archive.DB_NAME)) as app:  # the app is still running
        app.execute("SELECT * FROM users").fetchall()
        with pytest.raises(BackupError, match="still running"):
            archive.restore(made, data / archive.DB_NAME, WORDS)
    assert {p.name: p.read_bytes() for p in data.iterdir() if p.is_file() and not p.name.endswith(("-wal", "-shm"))} == before
    assert not list(data.glob("before-restore-*")) and not list(data.glob(".restore-*"))


@pytest.mark.parametrize("name", ["../evil.json", "/etc/passwd", "a/b.json", "..", "extra.json"])
def test_a_backup_cannot_write_outside_its_folder_or_bring_unlisted_files(tmp_path, name):
    out = tmp_path / "x.backup"
    with out.open("wb") as raw:
        sealed = SealedWriter(raw, WORDS)
        with gzip.GzipFile(fileobj=sealed, mode="wb") as packed, tarfile.open(fileobj=packed, mode="w|") as tar:
            archive._add_bytes(tar, "manifest.json", json.dumps({"made_at": "", "counts": {}, "files": {archive.DB_NAME: "0"}}).encode())
            archive._add_bytes(tar, name, b"x")
        sealed.close()
    into = tmp_path / "into"
    into.mkdir()
    with pytest.raises(BackupError, match="does not belong"):
        archive.inspect(out, WORDS, into=into)
    assert not list(into.iterdir())


def test_a_damaged_database_or_a_full_disk_makes_no_backup(data, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(10, 10, 1024))
    with pytest.raises(BackupError, match="too full"):
        make(data)
    monkeypatch.undo()
    raw = bytearray((data / archive.DB_NAME).read_bytes())
    raw[4096:8192] = b"\xff" * 4096
    (data / archive.DB_NAME).write_bytes(raw)
    with pytest.raises(BackupError, match="damaged|cannot be read"):
        make(data)
    assert not list((data / "backups").glob("*.backup")) and not list((data / "backups").glob(".work-*"))


def test_two_backups_never_run_into_each_other(data):
    (data / "backups").mkdir()
    with archive._one_at_a_time(data / "backups"), pytest.raises(BackupError, match="being made right now"):
        make(data)
    assert make(data).exists()


def whole(folder: Path, scratch: Path) -> list:
    """What the app would find if it were started this very moment."""
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir()
    for path in folder.glob(archive.DB_NAME + "*"):
        shutil.copyfile(path, scratch / path.name)
    assert (scratch / archive.DB_NAME).is_file(), "there is no database"
    return rows(scratch)


@pytest.mark.parametrize("journal_left", [False, True])
def test_there_is_a_whole_database_at_every_step_of_a_restore(data, tmp_path, monkeypatch, journal_left):
    made = make(data)
    crashed = tmp_path / "crashed"
    with closing(sqlite3.connect(data / archive.DB_NAME)) as app:
        app.execute("DELETE FROM ledger_entries WHERE id = 1")
        app.commit()  # still in the -wal file, as after a power cut
        shutil.copytree(data, crashed)
    (crashed / "later.done").write_text("")
    if journal_left:  # as with a database too damaged to open
        monkeypatch.setattr(archive, "_nobody_else", lambda _: None)
        monkeypatch.setattr(archive, "_keep_ai_spend", lambda *_: None)
    old, new, found, looking = ["Pokemon ETB"], ["LEGO 10311", "Pokemon ETB"], [], False

    def watched(real):
        def step(*args, **kw):
            nonlocal looking
            if not looking:
                looking = True
                found.append((whole(crashed, tmp_path / "scratch"), (crashed / "later.done").exists(), (crashed / (archive.DB_NAME + "-wal")).exists()))
                looking = False
            return real(*args, **kw)
        return step

    for name in ("replace", "rename", "link", "unlink", "remove", "mkdir", "chmod", "fsync"):
        monkeypatch.setattr(os, name, watched(getattr(os, name)))
    _, aside = archive.restore(made, crashed / archive.DB_NAME, WORDS)
    monkeypatch.undo()
    titles = [t for t, _, _ in found]
    if journal_left:  # for a moment the old database is without its journal, which is safe in the folder aside. The new one is never seen with it
        titles = [t if wal else new for t, _, wal in found]
        assert (aside / (archive.DB_NAME + "-wal")).exists()
    swap = titles.index(new)
    assert titles == [old] * swap + [new] * (len(titles) - swap) and 10 < swap < len(titles) - 1
    assert all(mark for _, mark, _ in found[:swap])  # the old database never without its marks: a job would run on it twice
    assert rows(crashed) == new and not (crashed / "later.done").exists()
    assert whole(aside, tmp_path / "scratch") == old and (aside / "later.done").exists()


def test_what_cannot_be_kept_aside_is_not_replaced(data, monkeypatch):
    def refuse(*_):
        raise OSError(18, "Invalid cross-device link")

    made = make(data)
    change(data, "DELETE FROM ledger_entries")
    monkeypatch.setattr(os, "link", refuse)
    full = lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device"))  # noqa: E731
    with monkeypatch.context() as disk, pytest.raises(BackupError, match="left as it is: .*No space left"):
        disk.setattr(shutil, "copy2", full)
        archive.restore(made, data / archive.DB_NAME, WORDS)
    assert rows(data) == [] and (data / "bar.done").exists() and not list(data.glob("before-restore-*")) and not list(data.glob(".restore-*"))
    _, aside = archive.restore(made, data / archive.DB_NAME, WORDS)  # a disk without second names: copied instead
    assert len(rows(data)) == 2 and rows(aside) == [] and (aside / "bar.done").exists()


def test_two_restores_never_run_into_each_other_or_lose_what_was_kept(data):
    made = make(data)
    change(data, "DELETE FROM ledger_entries")
    with archive._one_at_a_time(data / "backups"), pytest.raises(BackupError, match="being put back"):
        archive.restore(made, data / archive.DB_NAME, WORDS)
    assert rows(data) == []
    _, first = archive.restore(made, data / archive.DB_NAME, WORDS, now=NIGHT)
    _, second = archive.restore(made, data / archive.DB_NAME, WORDS, now=NIGHT)  # in the same second
    assert first != second and rows(first) == [] and len(rows(second)) == len(rows(data)) == 2


@pytest.mark.parametrize("next_one", ["backup", "restore"])
def test_an_unpacked_copy_left_by_a_killed_restore_goes_with_the_next_run(data, next_one):
    made = make(data)
    left = data / ".restore-abc"
    left.mkdir()
    (left / archive.DB_NAME).write_bytes(b"not encrypted")
    if next_one == "backup":
        make(data, NIGHT + timedelta(days=1))
    else:
        archive.restore(made, data / archive.DB_NAME, WORDS)
    assert not left.exists() and made.exists()


def test_a_copy_made_by_hand_with_an_odd_name_does_not_stop_the_backup(data):
    odd = ("compsapi_usage copy.json", "usage (old).json", "old marks.done")
    for name in odd:
        (data / name).write_text("{}")
    made = make(data)
    assert set(archive.inspect(made, WORDS)["files"]) == {archive.DB_NAME, "compsapi_usage.json", "bar.done"}
    archive.restore(made, data / archive.DB_NAME, WORDS)
    assert all((data / name).exists() for name in odd)


# ---- which ones stay -----------------------------------------------------------------------------------------------------------
def test_old_backups_thin_out_and_the_newest_always_stays():
    names = [archive.name_at(NIGHT - timedelta(days=n)) for n in range(400)] + ["notes.txt", "resell-intel-x.backup", ".lock"]
    gone = keep.to_delete(names, NIGHT)
    left = sorted(set(names) - set(gone), reverse=True)
    assert {"notes.txt", "resell-intel-x.backup", ".lock"} <= set(left)  # not ours, never touched
    days = [(NIGHT - archive.made_at(n)).days for n in left if archive.made_at(n)]
    assert days[:7] == list(range(7)) and len(days) in range(12, 17) and max(days) in range(120, 185)
    assert keep.to_delete([n for n in names if n not in gone], NIGHT) == []  # steady: the next round takes nothing more
    assert keep.to_delete(names[:1], NIGHT + timedelta(days=900), daily=0, weekly=0, monthly=0) == []  # the only one there is
    today = [archive.name_at(NIGHT - timedelta(hours=n)) for n in range(40)]
    assert keep.to_delete(today, NIGHT, daily=1, weekly=1, monthly=1) == []  # a busy day of hand-made ones is not thinned at once


def test_night_after_night_the_same_number_is_left():
    held: list[str] = []
    for n in range(500):
        now = NIGHT + timedelta(days=n)
        held.append(archive.name_at(now))
        gone = keep.to_delete(held, now)
        held = [h for h in held if h not in gone]
    assert len(held) in range(13, 18) and (now - archive.made_at(min(held))).days in range(120, 200)


def test_a_date_in_the_future_neither_counts_as_the_newest_nor_pushes_real_ones_out():
    real = [archive.name_at(NIGHT - timedelta(days=n)) for n in range(20)]
    ahead = [archive.name_at(NIGHT + timedelta(days=700 + n)) for n in range(20)]
    assert archive.newest_first([*ahead, *real, "notes.txt"], NIGHT) == [*real, *reversed(ahead)]
    assert keep.to_delete([*real, *ahead], NIGHT) == keep.to_delete(real, NIGHT)


# ---- S3 ------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("method, url, headers, sha, signature", [  # Amazon's own published examples
    ("GET", "https://examplebucket.s3.amazonaws.com/test.txt", {"Range": "bytes=0-9"}, offsite.EMPTY, "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"),
    ("PUT", "https://examplebucket.s3.amazonaws.com/test%24file.text", {"Date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"},
     "44ce7dd67c959e0d3524ffac1771dfbba87d2b6b4b4e99e42034a8b803f8b072", "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"),
    ("GET", "https://examplebucket.s3.amazonaws.com/?lifecycle=", {}, offsite.EMPTY, "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"),
    ("GET", "https://examplebucket.s3.amazonaws.com/?max-keys=2&prefix=J", {}, offsite.EMPTY, "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"),
])
def test_the_signature_is_the_one_amazon_publishes(method, url, headers, sha, signature):
    signed = offsite.sign(method, url, headers, key_id="AKIAIOSFODNN7EXAMPLE", secret="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", region="us-east-1",
                          payload_sha256=sha, now=datetime(2013, 5, 24, tzinfo=timezone.utc))
    assert signed["Authorization"].endswith(f"Signature={signature}")


class Bucket:
    """A small S3: remembers what was put, gives lists of two at a time."""

    def __init__(self) -> None:
        self.held: dict[str, bytes] = {}
        self.refuse: int | None = None
        self.lose = False
        self.asked: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        assert request.headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=key/") and "my secret" not in str(request.headers)
        if self.refuse:
            return httpx.Response(self.refuse, text="<Error><Code>AccessDenied</Code><Key>my-bucket</Key></Error>")
        key = request.url.path.removeprefix("/my-bucket").lstrip("/")
        if request.method == "PUT":
            if not self.lose:
                self.held[key] = request.read()
            return httpx.Response(200)
        if request.method == "DELETE":
            self.held.pop(key, None)
            return httpx.Response(204)
        if key:
            return httpx.Response(200, content=self.held[key]) if key in self.held else httpx.Response(404, text="<Error><Code>NoSuchKey</Code></Error>")
        after = request.url.params.get("continuation-token", "")
        names = sorted(k for k in self.held if k.startswith(request.url.params["prefix"]) and k > after)
        more = f"<NextContinuationToken>{names[1]}</NextContinuationToken>" if len(names) > 2 else ""
        return httpx.Response(200, text='<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">' + "".join(f"<Contents><Key>{k}</Key></Contents>" for k in names[:2]) + more + "</ListBucketResult>")

    def place(self) -> offsite.S3:
        return offsite.S3("https://acc.r2.cloudflarestorage.com", "my-bucket", "key", "my secret", prefix="resell-intel/", transport=httpx.MockTransport(self))


def test_the_offsite_copy_comes_back_the_same(tmp_path):
    bucket = Bucket()
    place = bucket.place()
    names = [archive.name_at(NIGHT + timedelta(days=n)) for n in range(5)]
    for name in names:
        (tmp_path / name).write_bytes(name.encode() * 100_000)
        place.put(tmp_path / name)
    bucket.held["resell-intel/holiday.jpg"] = bucket.held["other/x"] = b"mine"
    assert place.names() == names  # over three pages, and nothing that is not a backup
    place.get(names[3], tmp_path / "back")
    assert (tmp_path / "back").read_bytes() == names[3].encode() * 100_000
    place.delete([names[0], "holiday.jpg", "../other/x"])
    assert place.names() == names[1:] and {"resell-intel/holiday.jpg", "other/x"} <= set(bucket.held)
    with pytest.raises(BackupError, match="no such backup"):
        place.get(names[0], tmp_path / "gone")


def test_a_refusal_is_told_without_the_account_or_the_key(tmp_path):
    bucket = Bucket()
    bucket.refuse = 403
    with pytest.raises(BackupError) as said:
        bucket.place().names()
    assert "403, AccessDenied" in str(said.value) and "my-bucket" not in str(said.value) and "acc." not in str(said.value)

    def down(request):
        raise httpx.ConnectError("no route to acc.r2.cloudflarestorage.com")

    place = offsite.S3("https://acc.r2.cloudflarestorage.com", "my-bucket", "key", "s", transport=httpx.MockTransport(down))
    with pytest.raises(BackupError, match=r"^The storage could not be reached \(ConnectError\)\.$"):
        place.names()


@pytest.mark.parametrize("endpoint, region", [
    ("https://acc.r2.cloudflarestorage.com", "auto"), ("https://s3.eu-central-003.backblazeb2.com", "eu-central-003"),
    ("https://s3.eu-west-2.amazonaws.com", "eu-west-2"), ("https://s3.amazonaws.com", "us-east-1"),
])
def test_the_region_is_read_from_the_address(endpoint, region):
    assert offsite.region_of(endpoint) == region


@pytest.mark.parametrize("endpoint, fine", [("https://s3.example.com", True), ("http://s3.example.com", False), ("http://192.168.1.5:9000", True), ("http://minio:9000", True),
                                            ("https://s3.example.com/bucket", False), ("ftp://x", False), ("s3.example.com", False)])
def test_only_encrypted_connections_leave_the_house(endpoint, fine):
    if fine:
        offsite.S3(endpoint, "bucket", "k", "s")
    else:
        with pytest.raises(BackupError):
            offsite.S3(endpoint, "bucket", "k", "s")


def test_half_a_setup_is_an_error_and_none_is_none(tmp_path):
    def place(**kw):
        return offsite.offsite_for(Settings(_env_file=None, **kw), tmp_path)

    s3 = dict(backup_s3_endpoint="https://s3.example.com", backup_s3_bucket="bucket", backup_s3_key_id="k", backup_s3_secret="s")
    assert place() is None and isinstance(place(**s3), offsite.S3) and isinstance(place(backup_rsync_target="me@host:/backups"), offsite.Rsync)
    for missing in s3:
        with pytest.raises(BackupError, match="must all be set"):
            place(**{k: v for k, v in s3.items() if k != missing})
    with pytest.raises(BackupError, match="not both"):
        place(**s3, backup_rsync_target="me@host:/backups")


# ---- a server of one's own -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("target, fine", [
    ("backup@192.168.1.10:/srv/backups", True), ("me@host:backups", True), ("me@host:~/backups/", True), ("me@[fd00::1]:/b", True),
    ("host:/srv", False), ("/srv/backups", False), ("me@host", False), ("me@host:", False), ("-oProxyCommand=x@h:/b", False), ("me@host:/a/../b", False),
    ("me@host:-e sh", False), ("me@ho st:/b", False), ("me@host:/b;rm", False), ("me@host:/b$(x)", False), ("me@host::module", False),
])
def test_the_server_address_is_only_an_address(tmp_path, target, fine):
    if fine:
        offsite.Rsync(target, tmp_path)
    else:
        with pytest.raises(BackupError):
            offsite.Rsync(target, tmp_path)


def test_rsync_is_asked_for_exactly_what_is_meant(tmp_path, monkeypatch):
    place = offsite.Rsync("me@host:/b", tmp_path / "ssh", 2222)
    with pytest.raises(BackupError, match="ssh-key"):
        place.names()
    (tmp_path / "ssh").mkdir()
    place.key_path.write_text("k")
    ran = []

    def run(command, **kw):
        assert isinstance(command, list) and not kw.get("shell")
        ran.append(command)
        listing = "drwxr-xr-x 4,096 2026/12/24 03:10:00 .\n-rw------- 9 2026/12/24 03:10:00 resell-intel-20261224T031000Z.backup\n-rw------- 9 2026/12/24 03:10:00 notes.txt\n"
        return subprocess.CompletedProcess(command, 0, stdout=listing, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    name = archive.name_at(NIGHT)
    assert place.names() == [name]
    place.put(tmp_path / name)
    place.delete([name, "notes.txt"])
    place.delete(["notes.txt"])  # nothing of ours: rsync is not even started
    assert len(ran) == 3 and ran[1][-2:] == [str(tmp_path / name), "me@host:/b/"]
    assert "--delete" in ran[2] and [a for a in ran[2] if "clude" in a] == [f"--include=/{name}", "--exclude=*"]
    shell = ran[0][ran[0].index("-e") + 1]
    assert "BatchMode=yes" in shell and "-p 2222" in shell and "StrictHostKeyChecking=accept-new" in shell and "StrictHostKeyChecking=no" not in shell


def test_a_refusal_of_the_own_server_is_told(tmp_path, monkeypatch):
    place = offsite.Rsync("me@host:/b", tmp_path)
    place.key_path.write_text("k")
    said = "Warning: Permanently added 'host' to the list.\nme@host: Permission denied (publickey).\nrsync: closed"
    monkeypatch.setattr(subprocess, "run", lambda c, **k: subprocess.CompletedProcess(c, 255, stdout="", stderr=said))
    with pytest.raises(BackupError, match="Permission denied"):
        place.names()
    monkeypatch.setattr(subprocess, "run", lambda c, **k: (_ for _ in ()).throw(FileNotFoundError()))
    with pytest.raises(BackupError, match="not installed"):
        place.names()


# ---- every night ---------------------------------------------------------------------------------------------------------------
class Nights:
    """The nightly job with a clock of its own, a pretend bucket and a list of what the admin was told."""

    def __init__(self, data: Path, monkeypatch, *, offsite_too=True, **kw) -> None:
        self.now, self.told, self.reachable = NIGHT.replace(hour=0), [], True
        self.settings = Settings(_env_file=None, database_url=f"sqlite:///{data / archive.DB_NAME}", backup_passphrase=WORDS, **kw)
        self.bucket = Bucket()
        monkeypatch.setattr("app.services.backups.offsite_for", lambda *_: self.bucket.place() if offsite_too else None)
        self.start()

    def start(self) -> None:
        self.backups = Backups(self.settings, alert=self._alert, now=lambda: self.now)

    async def _alert(self, title, body):
        if self.reachable:
            self.told.append((title, body))
        return self.reachable

    def go(self, **step) -> bool | None:
        """Time passes, then the job looks at the clock. None when it is not time."""
        self.now += timedelta(**step)
        return asyncio.run(self.backups.run_once(by_itself=True)) if self.backups.due() else None


@pytest.fixture()
def nights(data, monkeypatch):
    return Nights(data, monkeypatch)


def test_one_a_night_a_few_minutes_after_the_first_start(nights):
    assert nights.go(minutes=5) is None and nights.go(minutes=6) is True  # the first one soon after the start
    assert nights.go(minutes=30) is None and nights.go(hours=2) is None
    assert nights.go(minutes=35) is True and nights.go(hours=1) is None  # 03:16
    assert nights.go(hours=22) is None and nights.go(hours=1, minutes=5) is True
    assert len(nights.bucket.held) == 3 and nights.told == []
    nights.start()  # a restart does not make another one, nor forget that there are some
    assert nights.go(minutes=20) is None and nights.backups.health()["ok"] and nights.backups.health()["offsite"]


def test_a_night_missed_while_the_server_was_off_is_caught_up(nights):
    nights.go(minutes=11)
    nights.now += timedelta(days=3)
    nights.start()
    assert nights.go(minutes=11) is True


def test_a_failure_is_told_once_a_day_tried_again_and_told_when_it_works_again(nights):
    nights.go(minutes=11)
    nights.bucket.refuse = 403
    assert nights.go(days=1, hours=4) is False
    assert [t for t, _ in nights.told] == ["Backup failed"] and "offsite copy failed" in nights.told[0][1] and "403" in nights.told[0][1]
    made = len(nights.backups.files())
    assert nights.go(minutes=20) is None and nights.go(minutes=15) is False  # after half an hour
    assert nights.go(minutes=45) is None and nights.go(minutes=20) is False  # then an hour
    assert len(nights.backups.files()) == made  # the one that is here is used again, not made anew each time
    assert len(nights.told) == 1 and nights.backups.health() == {"on": True, "ok": False, "hours_since": 1.7, "offsite": True}
    assert nights.go(days=1) is False and len(nights.told) == 2
    nights.bucket.refuse = None
    assert nights.go(hours=7) is True
    assert nights.told[-1][0] == "Backups work again" and nights.backups.health()["ok"]


def test_an_alert_that_did_not_get_through_is_sent_with_the_next_try(nights):
    nights.bucket.refuse, nights.reachable = 500, False
    assert nights.go(minutes=11) is False and nights.told == []
    nights.reachable = True
    assert nights.go(minutes=31) is False and len(nights.told) == 1


def test_a_copy_that_did_not_arrive_counts_as_failed(nights):
    nights.bucket.lose = True
    assert nights.go(minutes=11) is False and "did not arrive" in nights.told[0][1]


def test_no_all_clear_while_no_backup_can_be_made(data, nights):
    nights.now = NIGHT.replace(hour=22) - timedelta(days=1)
    nights.start()
    assert nights.go(minutes=11) is True
    good = (data / archive.DB_NAME).read_bytes()
    (data / archive.DB_NAME).write_bytes(good[:4096] + b"\xff" * 4096 + good[8192:])
    assert nights.go(hours=5) is False and nights.go(minutes=31) is False and nights.go(hours=1, minutes=1) is False
    assert [t for t, _ in nights.told] == ["Backup failed"] and not nights.backups.health()["ok"]
    (data / archive.DB_NAME).write_bytes(good)
    made = len(nights.backups.files())
    assert nights.go(hours=3, minutes=1) is True and len(nights.backups.files()) == made + 1
    assert nights.told[-1][0] == "Backups work again"


def test_who_asks_for_a_backup_gets_a_new_one(nights):
    nights.bucket.refuse = 403
    assert nights.go(minutes=11) is False and nights.go(minutes=31) is False and len(nights.backups.files()) == 1
    nights.now += timedelta(minutes=1)
    assert asyncio.run(nights.backups.run_once()) is False and len(nights.backups.files()) == 2  # the button, with only the offsite place still out of reach


def test_a_disk_so_full_that_nothing_can_be_noted_is_told_once_a_day(nights, monkeypatch):
    assert nights.go(minutes=11) is True
    note = Path.write_text

    def full(path, *args, **kw):
        if path.name.startswith("backup_status"):
            raise OSError(28, "No space left on device")
        return note(path, *args, **kw)

    monkeypatch.setattr(Path, "write_text", full)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(10, 10, 0))
    nights.now = NIGHT
    tries = [nights.go(minutes=5) for _ in range(12 * 20)]
    assert tries.count(False) == 6 and [t for t, _ in nights.told] == ["Backup failed"]
    assert nights.backups.health()["ok"] is False and "too full" in nights.backups.status()["error"]
    monkeypatch.undo()
    monkeypatch.setattr("app.services.backups.offsite_for", lambda *_: nights.bucket.place())
    assert nights.go(hours=6) is True and nights.told[-1][0] == "Backups work again"
    nights.start()
    assert nights.backups.health()["ok"] is True  # noted again


@pytest.mark.parametrize("restarted", [True, False])
def test_a_clock_that_was_ahead_for_an_hour_does_not_stop_the_backups(nights, restarted):
    assert nights.go(minutes=11) is True
    nights.now += timedelta(days=700)
    nights.start()  # the server comes up with the wrong time
    assert nights.go(minutes=11) is True and nights.go(minutes=30) is None
    ahead = nights.backups.files()[0].name
    nights.now -= timedelta(days=700)
    if restarted:
        nights.start()
    assert nights.go(minutes=1) is None and nights.go(minutes=11) is True  # at once
    assert nights.backups.health()["hours_since"] == 0 and nights.backups.files()[0].name < ahead
    assert [nights.go(days=1) for _ in range(5)] == [True] * 5
    assert nights.told == [] and ahead in [p.name for p in nights.backups.files()]


def test_a_failure_noted_with_the_wrong_time_is_tried_and_told_again(nights):
    nights.now += timedelta(days=700)
    nights.start()
    nights.bucket.refuse = 403
    assert nights.go(minutes=11) is False and len(nights.told) == 1
    nights.now -= timedelta(days=700)
    assert nights.go(minutes=1) is None and nights.go(minutes=11) is False and len(nights.told) == 2
    assert nights.backups.health()["hours_since"] == 0


def test_nothing_offsite_is_cleared_away_unless_the_new_one_is_there(nights):
    for n in range(30):
        nights.bucket.held[f"resell-intel/{archive.name_at(NIGHT - timedelta(days=n + 1))}"] = b"x"
    nights.bucket.lose = True
    nights.go(minutes=11)
    assert len(nights.bucket.held) == 30
    nights.bucket.lose = False
    assert nights.go(minutes=31) is True and len(nights.bucket.held) < 16


def test_without_an_offsite_place_the_backup_here_is_enough_and_off_is_off(data, monkeypatch):
    here = Nights(data, monkeypatch, offsite_too=False)
    assert here.go(minutes=11) is True and not here.backups.health()["offsite"]
    off = Nights(data, monkeypatch, backup_enabled=False)
    assert off.go(days=3) is None and off.backups.health()["on"] is False


def test_the_passphrase_is_never_one_that_everybody_knows():
    def words(**kw):
        return passphrase_of(Settings(_env_file=None, **kw))

    assert words(backup_passphrase="mine", session_secret="s" * 40) == "mine"
    assert words(session_secret="s" * 40) == "session:" + "s" * 40
    for kw in ({}, {"session_secret": "replace_with_generated_session_secret"}, {"session_secret": ""}, {"backup_passphrase": "replace_with_x"},
               {"session_secret": "s" * 40, "session_secret_made_here": True}):  # that one lies beside the database: lost with it
        with pytest.raises(BackupError, match="BACKUP_PASSPHRASE"):
            words(**kw)


# ---- the page, the health check and the alert ----------------------------------------------------------------------------------
def test_only_the_admin_sees_and_starts_backups(app, client, tmp_path):
    member = register_user(app, "friend@example.com")
    assert 'id="backups"' in client.get("/settings").text and 'id="backups"' not in member.get("/settings").text
    assert member.post("/settings/backup", follow_redirects=False).status_code == 403
    assert TestClient(app).post("/settings/backup", follow_redirects=False).headers["location"].startswith("/login")
    assert not (tmp_path / "backups").exists()
    assert client.get("/health").json()["backup"] == {"on": True, "ok": False, "hours_since": None, "offsite": False}
    assert client.post("/settings/backup", follow_redirects=False).headers["location"] == "/settings#backups"
    assert [p for p in (tmp_path / "backups").iterdir() if archive.made_at(p.name)]
    assert client.get("/health").json()["backup"]["ok"] is True


def test_the_page_says_at_once_when_there_is_nothing_to_encrypt_with(app, client, test_settings):
    assert "SESSION_SECRET from .env" in client.get("/settings").text
    test_settings.session_secret_made_here = True
    page = client.get("/settings").text
    assert "Not set up" in page and "set BACKUP_PASSPHRASE" in page and "SESSION_SECRET from .env" not in page


def test_the_admin_alert_reaches_telegram(test_settings, app):
    from app.services import notifier

    sent = []
    test_settings.telegram_bot_token, test_settings.telegram_chat_id = "1:tok", "42"
    assert asyncio.run(notifier.send_admin_alert(test_settings, app.state.session_factory, title="Backup failed", body="The disk is too full.",
                                                 http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, json={})))))
    telegram = [r.content.decode() for r in sent if str(r.url).startswith("https://api.telegram.org/bot1:tok/")]
    assert len(telegram) == 1 and "Backup failed" in telegram[0] and "too full" in telegram[0]


# ---- the command ---------------------------------------------------------------------------------------------------------------
@pytest.fixture()
def run(data, monkeypatch, capsys):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{data / archive.DB_NAME}", backup_passphrase=WORDS)
    monkeypatch.setattr(command, "get_settings", lambda: settings)

    def go(*args) -> str:
        assert command.main(list(args)) == 0
        return capsys.readouterr().out

    go.settings = settings
    return go


def test_the_commands_one_after_the_other(run, data):
    assert "No backups yet" in run("list")
    assert "Backup made: resell-intel-" in run("now")
    assert "here" in run("list") and "is good" in run("check") and "2 ledger entries" in run("check")
    change(data, "DELETE FROM ledger_entries")
    with pytest.raises(BackupError, match="Add --yes"):
        run("restore")
    assert rows(data) == []
    assert "Restored" in run("restore", "latest", "--yes") and rows(data) == ["LEGO 10311", "Pokemon ETB"]
    for wrong in ("resell-intel-20200101T000000Z.backup", "nonsense", "/no/such/file"):
        with pytest.raises(BackupError):
            run("check", wrong)


def test_the_commands_do_not_take_a_date_in_the_future_for_the_newest(run, data):
    run("now")
    ahead = archive.name_at(datetime.now(timezone.utc) + timedelta(days=700))
    real = next((data / "backups").glob("*.backup"))
    shutil.copy(real, real.with_name(ahead))
    said = run("check")
    assert f"Not using {ahead}" in said and f"{real.name} is good" in said and f"{ahead} is good" in run("check", ahead)
    assert run("list").splitlines()[0].startswith(real.name)
    assert ahead not in run("now")


def test_a_new_server_fetches_the_newest_from_offsite(run, data, monkeypatch):
    run("now")
    made = next((data / "backups").glob("*.backup"))
    bucket = Bucket()
    bucket.place().put(made)
    monkeypatch.setattr(command, "offsite_for", lambda *_: bucket.place())
    shutil.rmtree(data)
    assert "offsite" in run("list")
    said = run("restore", "--yes")
    assert "Fetching" in said and "Restored" in said and rows(data) == ["LEGO 10311", "Pokemon ETB"]


def test_the_restore_script_reads_as_it_should():
    script = Path(__file__).resolve().parents[1] / "restore.sh"
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0 and script.stat().st_mode & 0o100
    said = subprocess.run(["bash", str(script), "--help"], capture_output=True, text=True).stdout
    assert "./restore.sh --check" in said
    assert subprocess.run(["bash", str(script), "--nonsense"], capture_output=True).returncode == 2


@pytest.mark.parametrize("args, restored", [([], True), (["resell-intel-20261224T031000Z.backup"], True), (["bad"], False), (["breaks"], False)])
def test_the_restore_script_always_brings_the_app_back(tmp_path, args, restored):
    """With a stand-in for docker: checks first, stops the app only for a good backup, starts it again whatever happens."""
    here = tmp_path / "vps-app"
    (here / "data").mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[1] / "restore.sh", here)
    stand_ins = tmp_path / "bin"
    stand_ins.mkdir()
    for name, body in {
        "docker": 'echo "$*" >> "$CALLS"; case "$*" in *" check bad"*|*" restore breaks"*) exit 1;; esac; exit 0',
        "systemctl": 'echo "systemctl $*" >> "$CALLS"; case "$1" in show) echo inactive;; esac; exit 0',
    }.items():
        (stand_ins / name).write_text(f"#!/bin/sh\n{body}\n")
        (stand_ins / name).chmod(0o755)
    calls = tmp_path / "calls"
    calls.write_text("")
    done = subprocess.run(["bash", str(here / "restore.sh"), *args], capture_output=True, text=True, env={"PATH": f"{stand_ins}:/usr/bin:/bin", "CALLS": str(calls)})
    said = [re.sub(r"compose (?:run|exec) .*?vps-app ", "", c) for c in calls.read_text().splitlines()]
    assert (done.returncode == 0) is restored
    if args == ["bad"]:
        assert not any("stop" in c for c in said) and "Nothing was changed" in done.stdout
        return
    order = [next(i for i, c in enumerate(said) if part in c) for part in ("backup check", "systemctl stop resell-intel-updater.timer", "compose stop vps-app", "backup restore", "compose up -d", "systemctl start resell-intel-updater.timer")]
    assert order == sorted(order)
    assert ("running with the restored data" in done.stdout) is restored and ("did NOT happen" in done.stdout) is not restored


def test_the_image_has_what_a_backup_needs():
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    assert "rsync" in dockerfile and "openssh-client" in dockerfile
    assert sys.version_info >= (3, 11)  # hashlib.file_digest

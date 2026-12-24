"""Making a backup, checking it, and putting one back.

A backup holds the database and the small files beside it: what the app counts there (searches used this month, pauses a
shop asked for) and the marks that say which one-off jobs this database has had (``*.done``).
It is made with SQLite's own online backup, so the app keeps running and nothing half-written gets in. It is opened and
read back in full before it counts as made."""

from __future__ import annotations

import contextlib
import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.backup.sealed import BackupError, SealedReader, SealedWriter, sync_to_disk

NAME_RE = re.compile(r"^resell-intel-(\d{8}T\d{6})Z\.backup$")
PLAIN_NAME = re.compile(r"\.?[\w-][\w.-]*")  # what a file inside a backup may be called
DB_NAME = "resell_intel.db"
LEFT_OUT = {"version.json", "backup_status.json"}  # these belong to the running copy
STATE_MAX = 20 * 1024 * 1024
COUNTED = ("users", "deals", "ledger_entries", "watch_items")


def name_at(when: datetime) -> str:
    return f"resell-intel-{when.astimezone(timezone.utc):%Y%m%dT%H%M%S}Z.backup"


def made_at(name: str) -> datetime | None:
    m = NAME_RE.match(name)
    try:
        return datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) if m else None
    except ValueError:
        return None


def newest_first(names, now: datetime) -> list[str]:
    """Only the names of backups. One dated later than now was made while a clock was wrong: those come last."""
    return sorted((n for n in names if made_at(n)), key=lambda n: (made_at(n) <= now, n), reverse=True)


def snapshot(db_path: Path, dest: Path) -> dict[str, int]:
    """A consistent copy while the app goes on reading and writing. Returns how much is in it."""
    if not db_path.is_file():
        raise BackupError(f"There is no database at {db_path}.")
    with closing(sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)) as live, closing(sqlite3.connect(dest)) as copy:
        live.backup(copy)  # in one step: other connections can write meanwhile (WAL), and none of it gets in half
        copy.execute("PRAGMA journal_mode=DELETE")  # one plain file, without -wal and -shm beside it
    return check_database(dest)


def check_database(path: Path) -> dict[str, int]:
    try:
        with closing(sqlite3.connect(path, timeout=10)) as db:
            said = [row[0] for row in db.execute("PRAGMA integrity_check(5)")]
            if said != ["ok"]:
                raise BackupError(f"The database copy is damaged: {'; '.join(map(str, said))[:200]}")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return {name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] for name in COUNTED if name in tables}
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"The database copy cannot be read: {exc}") from exc


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _plain_files(data_dir: Path, *patterns: str) -> list[Path]:
    """The app's own files. A copy somebody made by hand ("usage (old).json") is not one of them."""
    return sorted(p for pattern in patterns for p in data_dir.glob(pattern) if PLAIN_NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink() and p.stat().st_size <= STATE_MAX)


def state_files(data_dir: Path) -> list[Path]:
    """What the app counts and remembers about the world outside: searches used, pauses, alerts sent."""
    return [p for p in _plain_files(data_dir, "*.json") if p.name not in LEFT_OUT]


def marks(data_dir: Path) -> list[Path]:
    """Which one-off jobs this database has had. They belong to it: without them a job would run twice, or never."""
    return _plain_files(data_dir, "*.done", ".*-raised")


def is_mark(name: str) -> bool:
    return name.endswith((".done", "-raised"))


def _readable_json(path: Path) -> bytes | None:
    try:
        json.loads(raw := path.read_bytes())
        return raw
    except (OSError, ValueError):
        return None


def make(db_path: Path, folder: Path, passphrase: str, *, now: datetime | None = None, git_sha: str = "") -> Path:
    """One new backup in ``folder``. The file appears under its name only once it was read back and found good."""
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    with _one_at_a_time(folder):
        return _make(db_path, folder, passphrase, now or datetime.now(timezone.utc), git_sha)


@contextlib.contextmanager
def _one_at_a_time(folder: Path):
    """The app's nightly backup, one made by hand and a restore are different programs: a lock file keeps them apart."""
    with (folder / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BackupError("Another backup is being made right now, or one is being put back.") from None
        yield


def _make(db_path: Path, folder: Path, passphrase: str, now: datetime, git_sha: str) -> Path:
    _clear_unpacked(db_path.parent, folder)
    size = db_path.stat().st_size if db_path.is_file() else 0
    wal = db_path.with_name(db_path.name + "-wal")
    size += wal.stat().st_size if wal.is_file() else 0
    if (free := shutil.disk_usage(folder).free) < 2 * size + 20 * 1024 * 1024:
        raise BackupError(f"The disk is too full for a backup: {free // 1024**2} MB free, about {(2 * size) // 1024**2 + 20} MB needed.")
    work = Path(tempfile.mkdtemp(prefix=".work-", dir=folder))
    try:
        copy = work / DB_NAME
        marked = {p.name: p.read_bytes() for p in marks(db_path.parent)}  # before the database: a job is marked after it is done
        counts = snapshot(db_path, copy)
        files = [copy]
        beside = marked | {p.name: raw for p in state_files(db_path.parent) if (raw := _readable_json(p)) is not None}
        for name, raw in beside.items():
            (work / name).write_bytes(raw)
            files.append(work / name)
        manifest = {"made_at": now.isoformat(), "git_sha": git_sha, "counts": counts, "files": {p.name: _sha256(p) for p in files}}
        part = work / "out.part"
        with part.open("wb") as raw_out:
            sealed = SealedWriter(raw_out, passphrase)
            with gzip.GzipFile(fileobj=sealed, mode="wb", compresslevel=6, mtime=0) as packed, tarfile.open(fileobj=packed, mode="w|") as tar:
                _add_bytes(tar, "manifest.json", json.dumps(manifest).encode())
                for path in files:
                    tar.add(path, arcname=path.name, filter=_plain)
            sealed.close()
            raw_out.flush()
            os.fsync(raw_out.fileno())
        os.chmod(part, 0o600)
        inspect(part, passphrase)
        done = folder / name_at(now)
        os.replace(part, done)
        sync_to_disk(folder)
        return done
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _clear_unpacked(data: Path, folder: Path) -> None:
    """What a run that was cut off left behind. It is not encrypted. Only for who holds the lock."""
    for old in (*folder.glob(".work-*"), *data.glob(".restore-*")):
        shutil.rmtree(old, ignore_errors=True)


def _plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mode = 0o600
    return info


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = _plain(tarfile.TarInfo(name))
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def inspect(path: Path, passphrase: str, into: Path | None = None) -> dict:
    """Opens a backup, reads all of it and compares every file with its fingerprint. Returns its manifest.

    With ``into``, the files are also written there. Only names the manifest lists, and only plain ones, are taken."""
    manifest: dict | None = None
    seen: dict[str, str] = {}
    try:
        with path.open("rb") as raw:
            sealed = SealedReader(raw, passphrase)
            with gzip.GzipFile(fileobj=sealed, mode="rb") as packed:
                with tarfile.open(fileobj=packed, mode="r|") as tar:
                    for info in tar:
                        source = tar.extractfile(info)
                        if source is None or not PLAIN_NAME.fullmatch(info.name):
                            raise BackupError("This backup holds something that does not belong in it.")
                        if manifest is None:
                            if info.name != "manifest.json" or info.size > 1024 * 1024:
                                raise BackupError("This backup has no list of its contents.")
                            manifest = json.loads(source.read())
                            continue
                        if info.name not in manifest["files"] or info.name in seen:
                            raise BackupError("This backup holds something that does not belong in it.")
                        digest = hashlib.sha256()
                        out = (into / info.name).open("wb") if into is not None else None
                        try:
                            while block := source.read(1024 * 1024):
                                digest.update(block)
                                if out is not None:
                                    out.write(block)
                            if out is not None:
                                out.flush()
                                os.fsync(out.fileno())
                        finally:
                            if out is not None:
                                out.close()
                        seen[info.name] = digest.hexdigest()
                while packed.read(1024 * 1024):  # to the very end, so that a file cut short is noticed
                    pass
            sealed.read()
    except BackupError:
        raise
    except (OSError, EOFError, ValueError, KeyError, TypeError, tarfile.TarError) as exc:
        raise BackupError(f"This backup cannot be read: {exc}") from exc
    if manifest is None or seen != manifest["files"] or DB_NAME not in seen:
        raise BackupError("This backup is not complete.")
    return manifest


def restore(path: Path, db_path: Path, passphrase: str, *, now: datetime | None = None) -> tuple[dict, Path | None]:
    """Puts a backup back. What was there is kept aside, never deleted. Returns (manifest, where the old files are).

    Everything is unpacked, checked and set aside first. Then the new database takes the place of the old one in a single
    step, so whenever this is cut off there is a whole database. If that was after the step, run it again: that clears up.
    Searches and AI money that were spent since the backup stay spent: the counts that are here now are kept, so an old
    backup never opens this month's caps again. The marks of one-off jobs go with the database they were made for."""
    folder = db_path.parent / "backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _one_at_a_time(folder):
        return _restore(path, db_path, passphrase, now or datetime.now(timezone.utc))


def _restore(path: Path, db_path: Path, passphrase: str, now: datetime) -> tuple[dict, Path | None]:
    data = db_path.parent
    _clear_unpacked(data, data / "backups")
    work = Path(tempfile.mkdtemp(prefix=".restore-", dir=data))
    try:
        manifest = inspect(path, passphrase, into=work)
        counts = check_database(work / DB_NAME)
        if counts != manifest["counts"]:
            raise BackupError("The unpacked database does not hold what the backup says it does.")
        _nobody_else(db_path)
        _keep_ai_spend(db_path, work / DB_NAME)
        new = [n for n in manifest["files"] if n == DB_NAME or is_mark(n) or _readable_json(data / n) is None]
        journals = [db_path.with_name(db_path.name + end) for end in ("-wal", "-shm", "-journal")]
        replaced = [db_path, *journals, *marks(data), *(data / n for n in new if n != DB_NAME and not is_mark(n))]
        aside = _set_aside([p for p in replaced if p.exists()], data, now)
        os.chmod(work / DB_NAME, 0o600)
        for journal in journals:  # left only by a damaged database; SQLite would play them into the new one
            journal.unlink(missing_ok=True)
        os.replace(work / DB_NAME, db_path)
        for mark in marks(data):
            if mark.name not in new:
                mark.unlink()
        for name in new:
            if name != DB_NAME:
                os.replace(work / name, data / name)
        sync_to_disk(data)
        return manifest, aside
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _set_aside(present: list[Path], data: Path, now: datetime) -> Path | None:
    """Gives every file a second name, in a new folder. All of them also stay where they are."""
    if not present:
        return None
    while (aside := data / f"before-restore-{now:%Y%m%dT%H%M%S}Z").exists():
        now += timedelta(seconds=1)
    aside.mkdir(mode=0o700)
    try:
        for old in present:
            try:
                os.link(old, aside / old.name)
            except OSError:  # not on this kind of disk, or not our own file
                shutil.copy2(old, aside / old.name)
                sync_to_disk(aside / old.name)
        sync_to_disk(aside)
        sync_to_disk(data)
    except OSError as exc:
        shutil.rmtree(aside, ignore_errors=True)
        raise BackupError(f"The data that is here now could not be kept aside, so it was left as it is: {exc}") from exc
    return aside


def _nobody_else(db_path: Path) -> None:
    """Refuses while the app still has the database open. Also folds the last writes (-wal) into the file set aside."""
    if not db_path.is_file():
        return
    try:
        with closing(sqlite3.connect(db_path, timeout=3)) as db:
            db.execute("PRAGMA journal_mode=DELETE").fetchone()  # SQLite allows this only to the last one there
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            raise BackupError("The app is still running. Stop it first (restore.sh does that for you).") from exc
    except sqlite3.DatabaseError:
        pass  # damaged, which is why it is being replaced


def _keep_ai_spend(now_path: Path, restored: Path) -> None:
    """The AI money of each day is the larger of the two counts, so that the monthly cap holds after a restore too."""
    if not now_path.is_file():
        return
    try:
        with closing(sqlite3.connect(now_path, timeout=3)) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(ai_usage_days)")]
            rows = db.execute(f"SELECT {', '.join(columns)} FROM ai_usage_days ORDER BY day DESC LIMIT 62").fetchall() if "day" in columns and "cost_usd" in columns else []
    except sqlite3.DatabaseError:
        return  # too damaged to tell
    with closing(sqlite3.connect(restored)) as db:
        there = {row[1] for row in db.execute("PRAGMA table_info(ai_usage_days)")}
        shared = [i for i, name in enumerate(columns) if name in there] if rows else []
        for row in rows if {"day", "cost_usd"} <= there else ():
            spent = dict(zip(columns, row, strict=True))
            old = db.execute("SELECT cost_usd FROM ai_usage_days WHERE day = ?", (spent["day"],)).fetchone()
            if old is None or (spent["cost_usd"] or 0) > (old[0] or 0):
                names = [columns[i] for i in shared]
                db.execute(f"INSERT OR REPLACE INTO ai_usage_days ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})", [row[i] for i in shared])
        db.commit()

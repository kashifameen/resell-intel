"""Runs the backups: one a night, a copy offsite, old ones cleared away, and an alert to the admin when one fails."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable

from app.backup import archive, keep
from app.backup.offsite import offsite_for
from app.backup.sealed import BackupError
from app.config import published

logger = logging.getLogger("resell-intel.backups")

TICK_SECONDS = 300
FIRST_AFTER = timedelta(minutes=10)
RETRY = (timedelta(minutes=30), timedelta(hours=1), timedelta(hours=3), timedelta(hours=6))
ALERT_AGAIN = timedelta(hours=23)

Alert = Callable[[str, str], Awaitable[object]]


def passphrase_of(settings) -> str:
    if not published(settings.backup_passphrase):
        return settings.backup_passphrase.strip()
    if settings.session_secret_made_here or published(settings.session_secret):  # one kept beside the database is lost with it
        raise BackupError("No passphrase to encrypt with: set BACKUP_PASSPHRASE (or a SESSION_SECRET of your own) in .env.")
    return "session:" + settings.session_secret


def database_path(settings) -> Path | None:
    url = settings.database_url
    if not url.startswith("sqlite:///") or url.endswith(":memory:"):
        return None
    return Path(url.replace("sqlite:///", "", 1))


def _time(raw) -> datetime | None:
    try:
        when = datetime.fromisoformat(raw)
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


class Backups:
    def __init__(self, settings, alert: Alert | None = None, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.settings, self.alert, self._now = settings, alert, now
        self.db_path = database_path(settings)
        self.folder = self.db_path.parent / "backups" if self.db_path else None
        self._status_path = self.db_path.with_name("backup_status.json") if self.db_path else None
        self._started = now()
        self._task: asyncio.Task | None = None
        self._busy = threading.Lock()
        self.running = False
        self._kept: dict = {}
        self._read()

    def _read(self) -> None:
        """What is known about the last ones; one made from the command line counts too."""
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            self._kept = dict(json.loads(self._status_path.read_text(encoding="utf-8")))

    @property
    def enabled(self) -> bool:
        return bool(self.settings.backup_enabled and self.db_path)

    # ---- when ------------------------------------------------------------------------------------------------------------------
    def due(self) -> bool:
        now = self._now()
        self._read()
        if not self.enabled or now - self._started < FIRST_AFTER:
            return False
        failed_at, fails = _time(self._kept.get("failed_at")), int(self._kept.get("fails") or 0)
        if failed_at is not None and fails:
            return now >= failed_at + RETRY[min(fails, len(RETRY)) - 1]
        last = _time(self._kept.get("ok_at"))
        if last is None:
            return True
        slot = now.replace(hour=min(23, max(0, self.settings.backup_hour_utc)), minute=10, second=0, microsecond=0)
        slot = slot if slot <= now else slot - timedelta(days=1)
        return last < slot

    async def start(self) -> None:
        if self.enabled:
            self._task = asyncio.create_task(self._run(), name="backups")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            with contextlib.suppress(Exception):
                if self.due():
                    await self.run_once()

    # ---- what ------------------------------------------------------------------------------------------------------------------
    async def run_once(self) -> bool:
        """One whole round. True when the backup was made and, if there is an offsite place, is there too."""
        if not self._busy.acquire(blocking=False):
            return False  # one is being made
        self.running = True
        self._read()
        try:
            error = await asyncio.to_thread(self._round)
        finally:
            self.running = False
            self._busy.release()
        now = self._now()
        was_failing = bool(self._kept.get("fails"))
        if error is None:
            self._kept.update(ok_at=now.isoformat(), fails=0, failed_at=None, error="")
        else:
            self._kept.update(fails=int(self._kept.get("fails") or 0) + 1, failed_at=now.isoformat(), error=error[:300])
        self._save()
        told = _time(self._kept.get("told_at"))
        if error is not None and (told is None or now - told >= ALERT_AGAIN):
            if await self._tell("Backup failed", f"{error} Last good backup: {self._age_text()}. It is tried again by itself."):
                self._kept["told_at"] = now.isoformat()
        elif error is None and was_failing and told is not None:
            await self._tell("Backups work again", "Tonight's backup was made and checked.")
        if error is None:
            self._kept["told_at"] = None
        self._save()
        return error is None

    def _round(self) -> str | None:
        """Runs in a thread. Returns what went wrong, or None."""
        now = self._now()
        error = None
        try:
            newest = self._newest()
            fresh = _time(self._kept.get("made_at"))
            if newest is None or fresh is None or now - fresh > timedelta(hours=6) or not self._kept.get("fails"):
                made = archive.make(self.db_path, self.folder, passphrase_of(self.settings), now=now, git_sha=self.settings.read_version_info()["git_sha"])
                self._kept.update(made_at=now.isoformat(), name=made.name, bytes=made.stat().st_size)
                logger.info("Backup made: %s (%d kB)", made.name, made.stat().st_size // 1024)
                newest = made
            for name in keep.to_delete([p.name for p in self.folder.iterdir()], now, **self._limits()):
                (self.folder / name).unlink(missing_ok=True)
        except BackupError as exc:
            return str(exc)
        except Exception as exc:
            logger.exception("The backup failed")
            return f"The backup could not be made ({type(exc).__name__})."
        try:
            place = offsite_for(self.settings, self.db_path.parent)
            if place is not None:
                there = place.names()
                if newest.name not in there:
                    place.put(newest)
                    there = place.names()
                    if newest.name not in there:
                        raise BackupError("The copy did not arrive.")
                self._kept.update(offsite_at=now.isoformat(), offsite=place.label, offsite_count=len(there))
                place.delete(keep.to_delete(there, now, **self._limits()))
        except BackupError as exc:
            error = f"The backup is on this server, but the offsite copy failed: {exc}"
        except Exception as exc:
            logger.exception("The offsite copy failed")
            error = f"The backup is on this server, but the offsite copy failed ({type(exc).__name__})."
        return error

    def _limits(self) -> dict[str, int]:
        s = self.settings
        return {"daily": s.backup_keep_daily, "weekly": s.backup_keep_weekly, "monthly": s.backup_keep_monthly}

    def files(self) -> list[Path]:
        """Newest first."""
        if self.folder is None or not self.folder.is_dir():
            return []
        return sorted((p for p in self.folder.iterdir() if archive.made_at(p.name)), key=lambda p: p.name, reverse=True)

    def _newest(self) -> Path | None:
        return next(iter(self.files()), None)

    def _save(self) -> None:
        if self._status_path is None:
            return
        try:
            part = self._status_path.with_suffix(".part")
            part.write_text(json.dumps(self._kept), encoding="utf-8")
            part.replace(self._status_path)
        except OSError as exc:
            logger.warning("The backup status could not be saved: %s", exc)

    async def _tell(self, title: str, body: str) -> bool:
        logger.warning("%s: %s", title, body)
        if self.alert is None:
            return False
        try:
            return bool(await self.alert(title, body))
        except Exception:
            logger.exception("The backup alert could not be sent")
            return False

    # ---- what is shown ---------------------------------------------------------------------------------------------------------
    def _age_text(self) -> str:
        last = _time(self._kept.get("made_at"))
        if last is None:
            return "none yet"
        hours = (self._now() - last).total_seconds() / 3600
        return f"{hours:.0f} hours ago" if hours < 48 else f"{hours / 24:.0f} days ago"

    def status(self) -> dict:
        """For the Settings page. No names of places or files' contents."""
        if not self.running:
            self._read()
        files = self.files()
        try:
            place, problem = (offsite_for(self.settings, self.db_path.parent) if self.db_path else None), ""
        except BackupError as exc:
            place, problem = None, str(exc)
        try:
            passphrase_of(self.settings)
            no_passphrase = False
        except BackupError as exc:
            problem, no_passphrase = str(exc), True
        return {
            "on": self.enabled, "running": self.running, "ok": bool(self._kept.get("ok_at")) and not self._kept.get("fails"), "error": problem or self._kept.get("error"), "no_passphrase": no_passphrase,
            "made_at": _time(self._kept.get("made_at")), "age": self._age_text(), "size": files[0].stat().st_size if files else 0, "count": len(files),
            "offsite": place.label if place else "", "offsite_at": _time(self._kept.get("offsite_at")), "own_passphrase": bool(self.settings.backup_passphrase.strip()),
        }

    def health(self) -> dict:
        """For /health, which anyone can read."""
        if not self.running:
            self._read()
        last = _time(self._kept.get("made_at"))
        return {"on": self.enabled, "ok": bool(self._kept.get("ok_at")) and not self._kept.get("fails"),
                "hours_since": round((self._now() - last).total_seconds() / 3600, 1) if last else None, "offsite": bool(self._kept.get("offsite_at"))}

"""python -m app.backup now | list | check <which> | restore <which> --yes | ssh-key

<which> is "latest", a name from the list, or the path of a file. A backup that is not here is fetched from the offsite place.
restore.sh runs these for you, with the app stopped."""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.backup import archive
from app.backup.offsite import Rsync, offsite_for
from app.backup.sealed import BackupError
from app.config import get_settings
from app.services.backups import Backups, database_path, passphrase_of


def find(which: str, folder: Path, place) -> Path:
    """The file to use, fetched from offsite when it is not here."""
    path = Path(which)
    if ("/" in which or path.is_file()) and which != "latest":
        if not path.is_file():
            raise BackupError(f"There is no file {which}.")
        return path
    here = {p.name: p for p in folder.iterdir() if archive.made_at(p.name)} if folder.is_dir() else {}
    if which == "latest":
        there = []
        if place is not None:
            try:
                there = place.names()
            except BackupError as exc:
                if not here:
                    raise
                print(f"Offsite could not be read ({exc}); using what is on this server.")
        now = datetime.now(timezone.utc)
        names = archive.newest_first({*here, *there}, now)
        if not names:
            raise BackupError("There is no backup, here or offsite.")
        which = names[0]
        if (last := max(names)) != which:
            print(f"Not using {last}: its date is in the future. If this server's clock is wrong, set it right first. To use that one all the same, give its name.")
    if which in here:
        return here[which]
    if archive.made_at(which) is None or place is None:
        raise BackupError(f"There is no backup called {which}.")
    print(f"Fetching {which} from {place.label} …")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = folder / (which + ".part")
    try:
        place.get(which, part)
        part.chmod(0o600)
        return part.replace(folder / which)
    finally:
        part.unlink(missing_ok=True)


def describe(manifest: dict) -> str:
    counts = ", ".join(f"{n} {name.replace('_', ' ')}" for name, n in manifest["counts"].items())
    return f"made {manifest['made_at'][:16].replace('T', ' ')} UTC, with {counts}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.backup", description="Encrypted backups of the app's data.")
    todo = parser.add_subparsers(dest="todo", required=True)
    todo.add_parser("now", help="make one now")
    todo.add_parser("list", help="what there is")
    todo.add_parser("check", help="open one and read all of it, changing nothing").add_argument("which", nargs="?", default="latest")
    put_back = todo.add_parser("restore", help="put one back (the app must be stopped)")
    put_back.add_argument("which", nargs="?", default="latest")
    put_back.add_argument("--yes", action="store_true", help="do it")
    todo.add_parser("ssh-key", help="show this server's key for BACKUP_RSYNC_TARGET")
    args = parser.parse_args(argv)
    settings = get_settings()
    db_path = database_path(settings)
    if db_path is None:
        raise BackupError("DATABASE_URL is not a database file.")
    folder = db_path.parent / "backups"
    if args.todo == "now":
        backups = Backups(settings)
        ok = asyncio.run(backups.run_once())
        said = backups.status()
        print(f"Backup made: {backups.files()[0].name}, {said['size'] / 1024 / 1024:.1f} MB" + (f", copied to {said['offsite']}" if said["offsite"] else ", on this server only") if ok else f"FAILED: {said['error']}")
        return 0 if ok else 1
    place = offsite_for(settings, db_path.parent)
    if args.todo == "ssh-key":
        if not isinstance(place, Rsync):
            raise BackupError("Set BACKUP_RSYNC_TARGET=user@host:/folder in .env first.")
        print(place.public_key())
        return 0
    if args.todo == "list":
        here = {p.name for p in folder.iterdir() if archive.made_at(p.name)} if folder.is_dir() else set()
        there = set(place.names()) if place is not None else set()
        for name in archive.newest_first(here | there, datetime.now(timezone.utc)):
            print(f"{name}  {'here' if name in here else '    '}  {'offsite' if name in there else ''}".rstrip())
        if not here | there:
            print("No backups yet.")
        return 0
    path = find(args.which, folder, place)
    if args.todo == "check":
        print(f"{path.name} is good: {describe(archive.inspect(path, passphrase_of(settings)))}.")
        return 0
    if not args.yes:
        raise BackupError(f"This would replace the data with {path.name}. Add --yes to do it, or use restore.sh.")
    manifest, aside = archive.restore(path, db_path, passphrase_of(settings))
    print(f"Restored {path.name}: {describe(manifest)}.")
    if aside is not None:
        print(f"What was there before is in {aside.parent.name}/{aside.name}. Delete that folder once all is well: it is not encrypted.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

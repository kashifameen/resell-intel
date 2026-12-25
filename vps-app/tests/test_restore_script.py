"""restore.sh as the owner runs it, with a stand-in for docker that runs the container's command here."""

import json
import os
import pty
import select
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.backup import archive

VPS_APP = Path(__file__).resolve().parents[1]
WORDS = "a passphrase of my own"
DAY = datetime(2026, 12, 20, 3, 10, tzinfo=timezone.utc)
NAME = archive.name_at(DAY)

DOCKER = """#!/bin/bash
echo "$*" >> "$CALLS"
cd "$HERE"
case "$2" in
  run) shift 8; [ -t 0 ] && exec "$@"; cat | "$@";;   # through a pipe, as docker does it
  up) KILL= python "$BIN/start_app.py";;
esac
"""
# what the app finds when it is started: like the real one, it makes an empty database when there is none
START_APP = """
import json, sqlite3
from pathlib import Path
db = sqlite3.connect("data/resell_intel.db")
db.execute("CREATE TABLE IF NOT EXISTS ledger_entries (id INTEGER PRIMARY KEY, title TEXT)")
found = {"titles": [r[0] for r in db.execute("SELECT title FROM ledger_entries ORDER BY id")], "marks": sorted(p.name for p in Path("data").glob("*.done"))}
Path("app_found.json").write_text(json.dumps(found))
"""
# "python -m app.backup restore ..." that is killed just before (or after) the new database is put in place
KILLED = """
import os, runpy, signal, sys
real = os.replace
def replace(src, dst):
    if str(dst).endswith("resell_intel.db"):
        if os.environ["KILL"] == "after":
            real(src, dst)
        os.kill(os.getpid(), signal.SIGKILL)
    real(src, dst)
os.replace = replace
sys.path.insert(0, os.environ["PYTHONPATH"])
sys.argv = sys.argv[2:]
runpy.run_module("app.backup", run_name="__main__")
"""


class Server:
    """A copy of the app's folder with a database, one backup of an earlier day, and the real restore.sh."""

    def __init__(self, tmp_path: Path) -> None:
        self.here = tmp_path / "vps-app"
        self.data, self.backups = self.here / "data", self.here / "data" / "backups"
        self.data.mkdir(parents=True)
        shutil.copy(VPS_APP / "restore.sh", self.here)
        self.titles("then")
        with closing(sqlite3.connect(self.data / archive.DB_NAME)) as db:
            db.execute("CREATE TABLE bulk AS SELECT randomblob(400000)")  # more than a pipe holds: a file copied onto itself is lost
        (self.data / "old.done").write_text("")
        self.backup = archive.make(self.data / archive.DB_NAME, self.backups, WORDS, now=DAY)
        self.titles("then", "since")
        (self.data / "since.done").write_text("")
        self.tmp = tmp_path / "tmp"
        stand_ins = tmp_path / "bin"
        for folder in (self.tmp, stand_ins):
            folder.mkdir()
        python = f'#!/bin/bash\ncase "$KILL $*" in [ab]*" restore "*) exec {sys.executable} "$BIN/killed.py" "$@";; esac\nexec {sys.executable} "$@"\n'
        for name, body in {"docker": DOCKER, "python": python, "systemctl": "#!/bin/sh\nexit 1\n", "start_app.py": START_APP, "killed.py": KILLED}.items():
            (stand_ins / name).write_text(body)
            (stand_ins / name).chmod(0o755)
        self.calls = tmp_path / "calls"
        self.calls.write_text("")
        self.env = {"PATH": f"{stand_ins}:/usr/bin:/bin", "HERE": str(self.here), "BIN": str(stand_ins), "CALLS": str(self.calls), "TMPDIR": str(self.tmp), "KILL": "", "PYTHONPATH": str(VPS_APP),
                    "PYTHONDONTWRITEBYTECODE": "1", "DATABASE_URL": f"sqlite:///data/{archive.DB_NAME}", "BACKUP_PASSPHRASE": WORDS}

    def titles(self, *titles: str) -> None:
        with closing(sqlite3.connect(self.data / archive.DB_NAME)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS ledger_entries (id INTEGER PRIMARY KEY, title TEXT)")
            db.execute("DELETE FROM ledger_entries")
            db.executemany("INSERT INTO ledger_entries (title) VALUES (?)", [(t,) for t in titles])
            db.commit()

    def run(self, *args, cwd: Path | None = None, **env) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", os.path.relpath(self.here / "restore.sh", cwd or self.here), *map(str, args)], cwd=cwd or self.here, env=self.env | env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)

    def kept(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.backups.iterdir() if p.name != ".lock"}

    def app_found(self) -> dict | None:
        path = self.here / "app_found.json"
        return json.loads(path.read_text()) if path.exists() else None


THEN = {"titles": ["then"], "marks": ["old.done"]}
NOW = {"titles": ["then", "since"], "marks": ["old.done", "since.done"]}


@pytest.fixture()
def server(tmp_path) -> Server:
    return Server(tmp_path)


@pytest.mark.parametrize("given", ["tab", "dot", "absolute", "symlink", "folder symlink", "from the backups folder", "from elsewhere", "name", "nothing"])
def test_a_backup_is_restored_and_never_lost_however_it_is_named(server, tmp_path, given):
    before, cwd = server.kept(), server.here
    (tmp_path / "link.backup").symlink_to(server.backup)
    (tmp_path / "all").symlink_to(server.backups)
    args = {"tab": f"data/backups/{NAME}", "dot": f"./data/../data/backups//{NAME}", "absolute": server.backup, "symlink": tmp_path / "link.backup", "folder symlink": tmp_path / "all" / NAME,
            "from the backups folder": NAME, "from elsewhere": f"vps-app/data/backups/{NAME}", "name": NAME, "nothing": None}[given]
    cwd = {"from the backups folder": server.backups, "from elsewhere": tmp_path}.get(given, cwd)
    done = server.run(*([args] if args else []), cwd=cwd)
    assert done.returncode == 0 and "Done: the app is running with the restored data" in done.stdout, done.stdout
    assert f"Restored {NAME}" in done.stdout and server.app_found() == THEN
    assert server.kept() == before


@pytest.mark.parametrize("what", ["good", "cut short", "rubbish"])
def test_a_file_from_another_folder_never_touches_the_backup_of_the_same_name(server, tmp_path, what):
    before = server.kept()
    given = tmp_path / "my downloads" / NAME
    given.parent.mkdir()
    given.write_bytes({"good": server.backup.read_bytes(), "cut short": server.backup.read_bytes()[:-40], "rubbish": b"x" * 5000}[what])
    was = given.read_bytes()
    checked = server.run("--check", f"my downloads/{NAME}", cwd=tmp_path)
    assert (checked.returncode == 0) is (what == "good") and server.app_found() is None, checked.stdout
    done = server.run(f"my downloads/{NAME}", cwd=tmp_path)
    if what == "good":
        assert done.returncode == 0 and server.app_found() == THEN, done.stdout
    else:
        assert done.returncode == 1 and "ERROR" in done.stdout and "Nothing was changed" in done.stdout, done.stdout
        assert "compose stop" not in server.calls.read_text() and server.app_found() is None
    assert server.kept() == before and given.read_bytes() == was


def test_a_file_from_another_folder_restores_on_a_new_server(server, tmp_path):
    brought = tmp_path / "brought.backup"
    brought.write_bytes(server.backup.read_bytes())
    shutil.rmtree(server.data)
    done = server.run(brought)
    assert done.returncode == 0 and server.app_found() == THEN, done.stdout


def test_a_failed_check_never_removes_a_backup(server):
    server.backup.write_bytes(server.backup.read_bytes()[:-40])
    before = server.kept()
    for args in ((f"data/backups/{NAME}",), (NAME,), (), ("--check", f"data/backups/{NAME}"), ("--check",)):
        done = server.run(*args)
        assert done.returncode == 1 and "ERROR" in done.stdout and server.kept() == before, done.stdout
    assert "Nothing was changed" in server.run().stdout and server.app_found() is None


def test_list_and_check_change_nothing(server, tmp_path):
    before, database = server.kept(), (server.data / archive.DB_NAME).read_bytes()
    assert f"{NAME}  here" in server.run("--list").stdout
    for args in ((), (NAME,), (f"data/backups/{NAME}",), (server.backup,)):
        done = server.run("--check", *args)
        assert done.returncode == 0 and f"{NAME} is good" in done.stdout, done.stdout
    for wrong in ("data/backups/none.backup", "/no/such/file", "none"):
        assert server.run("--check", wrong).returncode == 1 and server.run(wrong).returncode == 1
    assert server.kept() == before and (server.data / archive.DB_NAME).read_bytes() == database
    assert "compose stop" not in server.calls.read_text() and server.app_found() is None


@pytest.mark.parametrize("when, said, found", [("before", "did NOT happen. The app is running with the data it had", NOW["titles"]), ("after", "running with the restored data, but", THEN["titles"])])
def test_a_restore_that_is_killed_leaves_a_database_and_says_which(server, when, said, found):
    done = server.run(KILL=when)
    assert done.returncode == 137 and said in done.stdout and "Done:" not in done.stdout, done.stdout
    assert server.app_found()["titles"] == found
    assert list(server.data.glob(".restore-*"))
    again = server.run()
    assert again.returncode == 0 and server.app_found() == THEN, again.stdout
    assert not list(server.data.glob(".restore-*"))  # unpacked, so not encrypted
    asides = sorted(server.data.glob("before-restore-*"))
    with closing(sqlite3.connect(asides[0] / archive.DB_NAME)) as db:
        assert [r[0] for r in db.execute("SELECT title FROM ledger_entries ORDER BY id")] == NOW["titles"]  # the data of before is still there
    assert (asides[0] / "since.done").exists()


def test_the_app_comes_back_when_the_connection_is_lost(server):
    docker = Path(server.env["BIN"]) / "docker"
    docker.write_text(docker.read_text().replace("shift 8;", 'shift 8; case "$*" in *" restore "*) sleep 1;; esac;'))
    ours, its = pty.openpty()
    script = subprocess.Popen([*AT_A_TERMINAL, "bash", "restore.sh"], cwd=server.here, env=server.env, stdin=its, stdout=its, stderr=its)
    os.close(its)
    until = time.monotonic() + 20
    while " restore " not in server.calls.read_text() and time.monotonic() < until:
        time.sleep(0.05)
    os.close(ours)
    script.wait(timeout=30)
    assert "compose up" in server.calls.read_text() and server.app_found() in (NOW, THEN)


# with a terminal of its own, and with Ctrl-C working there also when these tests were started with "&", which makes a program ignore it
AT_A_TERMINAL = ("setsid", "--ctty", "env", "--default-signal=INT")


def _all_it_said(screen: int) -> str:
    """Everything on the terminal of a script that has ended. One read gives only what the kernel has passed on by then, and on a
    busy computer the last line comes a moment later."""
    said, until = b"", time.monotonic() + 20
    while time.monotonic() < until and select.select([screen], [], [], 1)[0]:
        try:
            more = os.read(screen, 100_000)
        except OSError:  # nobody has it open any more, and everything has been read
            break
        if not more:
            break
        said += more
    return said.decode(errors="replace")


# as the real one does it: a stop goes on in the background when the command is cut off, and "up" leaves an app that still runs alone
STOPPING = """  stop) [ ! -e "$BIN/on" ] || { [ -e "$BIN/stopping" ] || { setsid sh -c 'touch "$BIN/stopping"; sleep 1.5; rm -f "$BIN/on" "$BIN/stopping"' & }
        while [ -e "$BIN/on" ]; do sleep 0.05; done; };;
  up) [ ! -e "$BIN/on" ] || exit 0; touch "$BIN/on"; KILL= python"""


@pytest.mark.parametrize("docker_ends", ["cut off", "as if nothing happened"])  # the second when it was just done: bash then forgets the Ctrl-C
@pytest.mark.parametrize("times", [1, 6])
def test_ctrl_c_while_the_app_is_being_stopped_does_not_leave_it_down(server, times, docker_ends):
    stand_ins = Path(server.env["BIN"])
    docker = stand_ins / "docker"
    docker.write_text(docker.read_text().replace("  up) KILL= python", STOPPING if docker_ends == "cut off" else STOPPING.replace("stop) ", "stop) trap '' INT; ", 1)))
    (stand_ins / "on").touch()
    ours, its = pty.openpty()
    script = subprocess.Popen([*AT_A_TERMINAL, "bash", "restore.sh"], cwd=server.here, env=server.env, stdin=its, stdout=its, stderr=its)
    os.close(its)
    until = time.monotonic() + 20
    while not (stand_ins / "stopping").exists() and time.monotonic() < until:
        time.sleep(0.02)
    for _ in range(times):
        os.write(ours, b"\x03")
        time.sleep(0.2)
    code, said = script.wait(timeout=30), _all_it_said(ours)
    os.close(ours)
    assert code != 0, said
    assert "did NOT happen" in said and (stand_ins / "on").exists() and server.app_found() == NOW, said


def test_the_newest_is_not_one_that_a_wrong_clock_dated_in_the_future(server):
    ahead = archive.name_at(datetime.now(timezone.utc) + timedelta(days=700))
    shutil.copy(server.backup, server.backups / ahead)
    done = server.run("--check")
    assert f"{NAME} is good" in done.stdout and ahead in done.stdout and "future" in done.stdout, done.stdout
    server.backup.unlink()
    assert f"{ahead} is good" in server.run("--check").stdout  # when there is no other

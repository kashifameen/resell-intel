"""scripts/auto_update.sh on the home machine: Discord is only interrupted when the forwarder itself changed."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "auto_update.sh"
pytestmark = pytest.mark.skipif(not SCRIPT.exists() or not shutil.which("git") or not shutil.which("bash"),
                                reason="only in a full checkout with git and bash")


class Home:
    """A pretend home machine: a git remote, its clone, an installed forwarder, and stand-ins for systemctl, chown and pip."""

    def __init__(self, tmp: Path) -> None:
        self.dev, self.repo, self.installed, self.calls = tmp / "dev", tmp / "home", tmp / "installed", tmp / "calls"
        bin_dir, venv = tmp / "bin", self.installed / ".venv" / "bin"
        for folder in (bin_dir, venv, self.dev / "lxc-forwarder", self.dev / "vps-app"):
            folder.mkdir(parents=True)
        self._program(bin_dir / "systemctl", 'echo "systemctl $*" >> "$CALLS"; exit ${SYSTEMCTL_EXIT:-0}')
        self._program(bin_dir / "chown", "exit 0")
        self._program(venv / "pip", 'echo pip >> "$CALLS"; exit ${PIP_EXIT:-0}')
        self._program(venv / "python", f'exec "{sys.executable}" "$@"')
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(self.calls), "FORWARDER_DIR": str(self.installed),
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        for name, text in (("forwarder.py", "VERSION = 1\n"), ("requirements.txt", "httpx\n")):
            (self.dev / "lxc-forwarder" / name).write_text(text)
            (self.installed / name).write_text(text)
        self.git(tmp, "init", "-q", "--bare", "-b", "main", "origin.git")
        self.git(self.dev, "init", "-q", "-b", "main")
        self.git(self.dev, "remote", "add", "origin", str(tmp / "origin.git"))
        self.push("vps-app/app.txt", "1")
        self.git(tmp, "clone", "-q", "-b", "main", "origin.git", "home")

    @staticmethod
    def _program(path: Path, body: str) -> None:
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def git(self, folder: Path, *args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                       cwd=folder, env=self.env, check=True, capture_output=True)

    def push(self, name: str, text: str) -> None:
        (self.dev / name).write_text(text)
        self.git(self.dev, "add", "-A")
        self.git(self.dev, "commit", "-qm", "change")
        self.git(self.dev, "push", "-q", "origin", "main")

    def update(self, **env: str) -> list[str]:
        """Runs the updater once. Returns what it did to the machine."""
        self.calls.write_text("")
        self.last = subprocess.run(["bash", str(SCRIPT), "lxc", str(self.repo)], env={**self.env, **env}, capture_output=True, text=True)
        return self.calls.read_text().splitlines()

    def running(self) -> str:
        return (self.installed / "forwarder.py").read_text()


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


RESTART = "systemctl restart discord-forwarder"


def test_an_app_only_push_leaves_the_forwarder_running(home):
    assert home.update() == [] and home.last.returncode == 0
    home.push("vps-app/app.txt", "2")
    assert home.update() == [] and home.last.returncode == 0
    assert (home.repo / "vps-app/app.txt").read_text() == "2"  # the checkout itself did move on


def test_a_change_to_the_forwarder_restarts_it_once(home):
    home.push("lxc-forwarder/forwarder.py", "VERSION = 2\n")
    assert home.update() == [RESTART] and home.running() == "VERSION = 2\n"
    assert home.update() == []


def test_new_dependencies_are_installed_first_and_tried_again_if_that_fails(home):
    home.push("lxc-forwarder/requirements.txt", "httpx\nanyio\n")
    assert home.update(PIP_EXIT="1") == ["pip"] and home.last.returncode == 1
    assert home.update() == ["pip", RESTART]  # nothing new was pushed: it finishes what was left undone
    assert home.update() == []


def test_a_restart_that_failed_is_tried_again(home):
    home.push("lxc-forwarder/forwarder.py", "VERSION = 2\n")
    assert RESTART in home.update(SYSTEMCTL_EXIT="1") and home.last.returncode == 1
    home.push("vps-app/app.txt", "2")
    assert RESTART in home.update() and home.last.returncode == 0
    assert home.update() == []


def test_taking_back_a_bad_dependency_installs_the_old_one_again(home):
    home.push("lxc-forwarder/requirements.txt", "httpx==0\n")
    home.push("lxc-forwarder/forwarder.py", "def (\n")
    assert home.update() == ["pip"] and home.last.returncode == 1
    home.push("lxc-forwarder/forwarder.py", "VERSION = 1\n")
    home.push("lxc-forwarder/requirements.txt", "httpx\n")
    assert home.update() == ["pip", RESTART] and home.update() == []


def test_a_forwarder_that_does_not_load_never_replaces_the_running_one(home):
    home.push("lxc-forwarder/forwarder.py", "def (\n")
    assert home.update() == [] and home.last.returncode == 1 and home.running() == "VERSION = 1\n"
    home.push("lxc-forwarder/forwarder.py", "VERSION = 3\n")
    assert home.update() == [RESTART] and home.running() == "VERSION = 3\n"


def test_the_real_forwarder_loads_the_way_the_updater_tries_it():
    pytest.importorskip("discord")
    source = SCRIPT.parents[1] / "lxc-forwarder"
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("DISCORD", "INGEST"))}
    done = subprocess.run([sys.executable, "-B", "-c", "import forwarder"], cwd=source, env=clean, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-500:]


def test_the_updater_never_writes_through_a_link_left_in_a_folder_the_app_or_forwarder_owns(home, tmp_path):
    treasure = tmp_path / "root-only.txt"
    treasure.write_text("untouched")
    (home.installed / "forwarder.py").unlink()
    (home.installed / "forwarder.py").symlink_to(treasure)
    home.push("lxc-forwarder/forwarder.py", "VERSION = 9\n")
    assert home.update() == [RESTART]
    assert treasure.read_text() == "untouched" and home.running() == "VERSION = 9\n" and not (home.installed / "forwarder.py").is_symlink()
    data = home.repo / "vps-app" / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "version.json").symlink_to(treasure)
    home.push("vps-app/app.txt", "2")
    for name in ("docker", "sleep"):
        home._program(tmp_path / "bin" / name, "exit 0")
    done = subprocess.run(["bash", str(SCRIPT), "vps", str(home.repo)], env=home.env, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert treasure.read_text() == "untouched" and '"git_sha"' in (data / "version.json").read_text()

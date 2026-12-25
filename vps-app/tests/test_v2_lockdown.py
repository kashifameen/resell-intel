"""24 Dec 2026, phase 1 of the v2 upgrades: nobody pushes to main by a stored permission, sign-up needs the invite code, and
every reader gives the app's own name."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services import ebay_uk, listing_images
from app.services.remote_fetch import set_remote_fetcher
from app.services.user_agent import PAGE_READER

from test_forwarder import _load_forwarder_module

REPO = Path(__file__).resolve().parents[2]
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 600


def test_no_stored_permission_reaches_main():
    allowed = json.loads((REPO / ".claude" / "settings.json").read_text())["permissions"]["allow"]
    assert not [rule for rule in allowed if re.search(r"\bmain\b|\bpush\b|\bmerge\b", rule)]


# A command that puts something on main: a push that names it (or names no branch at all), or a merge of a pull request. Reacting
# to main, as the deploy and release workflows do, is no push
_PUSH_RE = re.compile(r"\bgit\b[^\n|;&]*\spush\b([^\n|;&]*)")
_ON_MAIN_RE = re.compile(r"(?:^|[\s:/\"'+])(?:main|master)(?=$|[\s\"'])")
_OTHER_WAY_RE = re.compile(r"\bgh\s+pr\s+merge\b|\bgh\s+repo\s+create\b[^\n]*\s--push\b|git/refs/heads/(?:main|master)\b|/pulls/[^\s/]+/merge\b")


def pushes_to_main(text: str) -> list[str]:
    found = []
    for line in text.replace("\\\n", " ").splitlines():
        code = re.sub(r"(?:^|\s)#.*", "", line)
        pushed = _PUSH_RE.search(code)
        no_branch = pushed is not None and len([w for w in pushed[1].split() if not w.startswith("-")]) < 2 and "--tags" not in pushed[1]
        if (pushed and (no_branch or _ON_MAIN_RE.search(pushed[1]))) or _OTHER_WAY_RE.search(code):
            found.append(line.strip())
    return found


@pytest.mark.parametrize("line,bad", [
    ("git push -u origin main", True), ("  git push origin HEAD:main", True), ('git push origin "HEAD:refs/heads/main"', True), ("git -C /srv push --force origin +master", True), ("git push", True),
    ("git push origin", True), ("git push \\\n  origin main", True), ('gh repo create "${REPO_NAME}" --private --source=. --remote=origin --push', True), ("gh pr merge 5 --squash", True),
    ("gh api -X PATCH repos/a/b/git/refs/heads/main -f sha=1", True),
    ('git push -u origin "HEAD:refs/heads/${BRANCH}"', False), ("git push origin feat/main-menu", False), ("git push origin v2.2.0", False), ("# git push origin main", False),
    ("git fetch origin main", False), ("git switch main  # never push here", False), ("  push:\n    branches: [main]", False), ("gh pr create --base main --head x", False),
    ('echo "Pushed to the branch ${BRANCH}. main was not touched."', False)])
def test_what_counts_as_a_push_to_main(line, bad):
    assert bool(pushes_to_main(line)) is bad


def test_no_script_or_workflow_pushes_to_main():
    files = [p for folder in ("scripts", ".github") for p in (REPO / folder).rglob("*") if p.is_file()]
    files += [p for p in (*REPO.glob("*.sh"), *(REPO / "vps-app").glob("*.sh"), *(REPO / "vps-app" / "ui").glob("*.sh"), *(REPO / "android-app").glob("*.sh"),
                          *(REPO / "lxc-forwarder").glob("*"), REPO / "README.md") if p.is_file()]
    assert {"init_github.sh", "auto_update.sh", "deploy-trigger.yml", "README.md"} <= {p.name for p in files}
    assert not {p.name: found for p in files if (found := pushes_to_main(p.read_text(encoding="utf-8", errors="replace")))}
    assert "before pushing to" not in (REPO / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("start,wanted,new_repo,pushed", [
    ("main", "", False, "setup/"), ("main", "main", False, "setup/"), ("feat/x", "", False, "feat/x"), ("main", "lanes", False, "lanes"), ("main", "", True, "setup/")])
def test_the_setup_script_pushes_a_branch_and_says_how_to_open_a_pull_request(tmp_path, start, wanted, new_repo, pushed):
    """Run for real, with a folder standing in for GitHub, and stand-ins for gh and ssh."""
    import os
    import subprocess

    work, remote, tools = tmp_path / "work", tmp_path / "remote", tmp_path / "bin"
    for folder in (work / "scripts", remote / "owner", tools):
        folder.mkdir(parents=True)
    shutil.copy(REPO / "scripts" / "init_github.sh", work / "scripts")
    bare = remote / "owner" / "resell-intel.git"
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "CALLS": str(tmp_path / "calls"),
           "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com", **({"BRANCH": wanted} if wanted else {})}
    (tmp_path / "gitconfig").write_text(f'[url "{remote}/"]\n\tinsteadOf = https://github.com/\n[init]\n\tdefaultBranch = main\n')
    (tools / "gh").write_text(f"""#!/bin/bash
echo "$*" >> "$CALLS"
case "$1 $2" in
  "api user") echo owner;;
  "repo view") [ -d "{bare}" ];;
  "repo create") git init -q --bare "{bare}";;
  "repo deploy-key") [ "$3" != add ] || cat > /dev/null;;
esac
""")
    (tools / "ssh").write_text("#!/bin/bash\necho ssh-ed25519 AAAA\n")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    git = lambda *a, at=work: subprocess.run(["git", *a], cwd=at, env=env, check=True, capture_output=True, text=True).stdout  # noqa: E731
    git("init", "-q", "-b", start)
    if not new_repo:
        git("init", "-q", "--bare", str(bare))
    done = subprocess.run(["bash", str(work / "scripts" / "init_github.sh")], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    branch, = git("for-each-ref", "--format=%(refname:short)", "refs/heads", at=bare).split()
    assert branch.startswith(pushed) and branch != "main" and f"branch {branch}. main was not touched" in done.stdout
    assert ("has no main yet" in done.stdout) is new_repo and ("gh pr create --base main" in done.stdout) is not new_repo
    assert "--push" not in (tmp_path / "calls").read_text()


def test_sign_up_needs_the_invite_code_unless_the_owner_says_otherwise(test_settings, monkeypatch):
    monkeypatch.delenv("OPEN_REGISTRATION", raising=False)
    assert Settings(_env_file=None).open_registration is False
    form = {"email": "friend@example.com", "password": "garden-shed-42"}
    closed = {k: v for k, v in test_settings.model_dump().items() if k != "open_registration"}
    app = create_app(custom_settings=Settings(_env_file=None, **closed))  # as on a server whose .env says nothing about it
    web = TestClient(app)
    assert 'name="invite_code"' in web.get("/register").text
    assert web.post("/register", data=form, follow_redirects=False).status_code == 403
    assert web.post("/register", data={**form, "invite_code": "wrong"}, follow_redirects=False).status_code == 403
    assert web.post("/register", data={**form, "invite_code": "INVITE-2026"}, follow_redirects=False).status_code == 303
    again = TestClient(app).post("/login", data={"email": form["email"], "password": form["password"]}, follow_redirects=False)
    assert again.status_code == 303 and again.headers["location"] == "/"


def test_no_reader_calls_itself_a_browser():
    sources = [*(REPO / "vps-app" / "app").rglob("*.py"), *(REPO / "lxc-forwarder").glob("*.py"), *(REPO / "vps-app" / "scripts").rglob("*.py")]
    assert len(sources) > 50
    assert not [p.name for p in sources if re.search(r"Mozilla/|AppleWebKit|Chrome/\d", p.read_text(encoding="utf-8"))]
    assert PAGE_READER.startswith("resell-intel/") and "@" not in PAGE_READER


@pytest.fixture()
def names():
    """Every request made through it answers with a photo; the names given are kept."""
    seen: list[str] = []

    def answer(request):
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return client, seen


def test_the_photo_reader_and_the_ebay_reader_give_their_own_name(names, monkeypatch):
    client, seen = names
    set_remote_fetcher(None)
    monkeypatch.setattr(ebay_uk, "PAGE_READS", True)
    monkeypatch.setattr(ebay_uk, "DIRECT_FALLBACK", True)

    async def go():
        photos = await listing_images.fetch_listing_images(["https://cdn.shopify.com/a.png"], http_client=client)
        await listing_images.find_og_image(client, "https://www.ebay.co.uk/itm/117318210332")
        await ebay_uk.fetch_ebay_uk_sold_comps_checked("LEGO 10311", http_client=client)
        await ebay_uk.fetch_ebay_uk_active_asks("LEGO 10311", http_client=client)
        await ebay_uk.fetch_ebay_uk_listing_counts("LEGO 10311", http_client=client)
        await ebay_uk.verify_listing_url("https://www.ebay.co.uk/itm/117318210332", http_client=client)
        return photos

    assert len(asyncio.run(go())) == 1  # and it still brings the photo
    assert len(seen) == 7 and set(seen) == {PAGE_READER}


def test_the_forwarder_gives_one_name_to_ebay_and_to_the_app():
    forwarder = _load_forwarder_module()
    assert forwarder.EBAY_HEADERS["User-Agent"].startswith(forwarder.USER_AGENT) and forwarder.USER_AGENT.startswith("resell-intel-forwarder/")


def test_ebays_search_pages_are_left_alone_unless_switched_on(names, monkeypatch):
    client, seen = names
    assert Settings(_env_file=None).ebay_page_reads is False
    monkeypatch.setattr(ebay_uk, "PAGE_READS", False)
    monkeypatch.setattr(ebay_uk, "DIRECT_FALLBACK", True)

    async def go():
        return (await ebay_uk.fetch_ebay_uk_sold_comps_checked("LEGO 10311", http_client=client),
                await ebay_uk.fetch_ebay_uk_active_asks("LEGO 10311", http_client=client),
                await ebay_uk.fetch_ebay_uk_listing_counts("LEGO 10311", http_client=client))

    assert asyncio.run(go()) == (([], False), (None, []), (None, None)) and seen == []  # not read, which is not "no sales"

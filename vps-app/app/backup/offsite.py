"""The second place backups are kept: S3-compatible storage, or a machine of your own over SSH (rsync).

Both only ever see encrypted files. Both do four things: list, put, get, delete."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import shlex
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlsplit

import httpx

from app.backup.archive import NAME_RE
from app.backup.sealed import BackupError

EMPTY = hashlib.sha256(b"").hexdigest()


class Offsite(Protocol):
    label: str

    def names(self) -> list[str]: ...
    def put(self, path: Path) -> None: ...
    def get(self, name: str, dest: Path) -> None: ...
    def delete(self, names: list[str]) -> None: ...


def offsite_for(settings, data_dir: Path) -> Offsite | None:
    """The target set up in .env, or None. Half a setup is an error, not silence."""
    s3 = [settings.backup_s3_endpoint, settings.backup_s3_bucket, settings.backup_s3_key_id, settings.backup_s3_secret]
    if any(s3) and settings.backup_rsync_target:
        raise BackupError("Set up either BACKUP_S3_… or BACKUP_RSYNC_TARGET, not both.")
    if any(s3):
        if not all(s3):
            raise BackupError("BACKUP_S3_ENDPOINT, BACKUP_S3_BUCKET, BACKUP_S3_KEY_ID and BACKUP_S3_SECRET must all be set.")
        return S3(*s3, region=settings.backup_s3_region, prefix=settings.backup_s3_prefix)
    if settings.backup_rsync_target:
        return Rsync(settings.backup_rsync_target, data_dir / "backup_ssh", settings.backup_rsync_port)
    return None


# ---- S3 ------------------------------------------------------------------------------------------------------------------------

def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def sign(method: str, url: str, headers: dict[str, str], *, key_id: str, secret: str, region: str, payload_sha256: str, now: datetime) -> dict[str, str]:
    """AWS Signature Version 4 for S3. Returns the headers to send, the given ones included."""
    parts = urlsplit(url)
    stamp, day = f"{now:%Y%m%dT%H%M%SZ}", f"{now:%Y%m%d}"
    sent = {**headers, "Host": parts.netloc, "x-amz-content-sha256": payload_sha256, "x-amz-date": stamp}
    lower = {k.lower(): " ".join(v.split()) for k, v in sent.items()}
    names = ";".join(sorted(lower))
    query = "&".join(sorted(parts.query.split("&"))) if parts.query else ""
    canonical = "\n".join([method, parts.path or "/", query, *(f"{k}:{lower[k]}" for k in sorted(lower)), "", names, payload_sha256])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(b"AWS4" + secret.encode("utf-8"), day), region), "s3"), "aws4_request")
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return {**sent, "Authorization": f"AWS4-HMAC-SHA256 Credential={key_id}/{scope},SignedHeaders={names},Signature={signature}"}


def region_of(endpoint: str) -> str:
    """Backblaze and AWS name the region in the address; Cloudflare R2 calls it "auto"."""
    host = urlsplit(endpoint).hostname or ""
    m = re.match(r"^s3[.-]([a-z]{2}(?:-[a-z]+)+-\d+)\.(?:backblazeb2|amazonaws)\.com$", host)
    return m.group(1) if m else "us-east-1" if host == "s3.amazonaws.com" else "auto"


def _close_by(host: str) -> bool:
    """This machine, its Docker network or the home network: plain http is fine there (the files are encrypted already)."""
    try:
        address = ipaddress.ip_address(host)
        return address.is_loopback or address.is_private
    except ValueError:
        return "." not in host


class S3:
    label = "S3 storage"

    def __init__(self, endpoint: str, bucket: str, key_id: str, secret: str, *, region: str = "", prefix: str = "", transport: httpx.BaseTransport | None = None) -> None:
        self._endpoint = endpoint.strip().rstrip("/")
        parts = urlsplit(self._endpoint)
        if not parts.hostname or parts.path or parts.query or (parts.scheme != "https" and not (parts.scheme == "http" and _close_by(parts.hostname))):
            raise BackupError("BACKUP_S3_ENDPOINT must be an https:// address without a path (http:// only on your own network); the bucket goes in BACKUP_S3_BUCKET.")
        if not re.fullmatch(r"[A-Za-z0-9][\w.-]{1,62}", bucket.strip()):
            raise BackupError("BACKUP_S3_BUCKET is not a bucket name.")
        self._bucket, self._key_id, self._secret = bucket.strip(), key_id.strip(), secret.strip()
        self._region = region.strip() or region_of(self._endpoint)
        self._prefix = prefix.strip().strip("/") + "/" if prefix.strip().strip("/") else ""
        self._transport = transport

    def _url(self, name: str = "", query: dict[str, str] | None = None) -> str:
        path = f"/{self._bucket}" + (f"/{quote(self._prefix + name, safe='/-_.~')}" if name else "")
        asked = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted((query or {}).items()))
        return f"{self._endpoint}{path}" + (f"?{asked}" if asked else "")

    def _ask(self, client: httpx.Client, method: str, url: str, *, sha: str = EMPTY, headers: dict | None = None, content=None, stream=False) -> httpx.Response:
        signed = sign(method, url, headers or {}, key_id=self._key_id, secret=self._secret, region=self._region, payload_sha256=sha, now=datetime.now(timezone.utc))
        reply = client.send(client.build_request(method, url, headers=signed, content=content), stream=stream)
        if not 200 <= reply.status_code < 300:
            reply.read()
            code = re.search(r"<Code>(\w+)</Code>", reply.text or "")
            reply.close()
            if code and code.group(1) == "NoSuchKey":
                raise BackupError("There is no such backup in the storage.")
            raise BackupError(f"The storage refused ({reply.status_code}{', ' + code.group(1) if code else ''}).")
        return reply

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=httpx.Timeout(60, read=300, write=300), transport=self._transport, follow_redirects=False)

    def names(self) -> list[str]:
        found: list[str] = []
        more = ""
        with _said_plainly(), self._client() as client:
            for _ in range(20):
                query = {"list-type": "2", "prefix": self._prefix + "resell-intel-", **({"continuation-token": more} if more else {})}
                tree = ET.fromstring(self._ask(client, "GET", self._url(query=query)).content)
                space = tree.tag.split("}")[0] + "}" if tree.tag.startswith("{") else ""
                found += [(el.text or "").removeprefix(self._prefix) for el in tree.iter(f"{space}Key")]
                more = tree.findtext(f"{space}NextContinuationToken") or ""
                if not more:
                    break
        return sorted(n for n in found if NAME_RE.match(n))

    def put(self, path: Path) -> None:
        with path.open("rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        with _said_plainly(), self._client() as client, path.open("rb") as f:
            headers = {"Content-Length": str(path.stat().st_size), "Content-Type": "application/octet-stream"}
            self._ask(client, "PUT", self._url(path.name), sha=sha, headers=headers, content=iter(lambda: f.read(256 * 1024), b""))

    def get(self, name: str, dest: Path) -> None:
        with _said_plainly(), self._client() as client:
            reply = self._ask(client, "GET", self._url(name), stream=True)
            try:
                with dest.open("wb") as out:
                    for block in reply.iter_bytes(256 * 1024):
                        out.write(block)
            finally:
                reply.close()

    def delete(self, names: list[str]) -> None:
        with _said_plainly(), self._client() as client:
            for name in names:
                if NAME_RE.match(name):
                    self._ask(client, "DELETE", self._url(name))


class _said_plainly:
    """Turns a network failure into words, without the address (its host names the account)."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind, exc, tb) -> None:
        if isinstance(exc, httpx.HTTPError):
            raise BackupError(f"The storage could not be reached ({type(exc).__name__}).") from None
        if isinstance(exc, ET.ParseError):
            raise BackupError("The storage gave an answer that is not S3's. Check BACKUP_S3_ENDPOINT.") from None


# ---- a machine of your own -----------------------------------------------------------------------------------------------------

class Rsync:
    label = "your own server"

    def __init__(self, target: str, ssh_dir: Path, port: int = 22) -> None:
        target = target.strip().rstrip("/")
        if not re.fullmatch(r"[\w.-]+@(?:[\w.-]+|\[[0-9A-Fa-f:]+\]):(?:/|~/)?[\w][\w./ -]*", target) or ".." in target:
            raise BackupError("BACKUP_RSYNC_TARGET must look like user@host:/folder.")
        self._target, self._dir, self._port = target, ssh_dir, int(port)

    @property
    def key_path(self) -> Path:
        return self._dir / "id_ed25519"

    def public_key(self) -> str:
        """Makes this server's own key the first time. The private half never leaves the data folder."""
        if not self.key_path.exists():
            self._dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self._dir, 0o700)
            self._run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "resell-intel-backup", "-f", str(self.key_path)])
        return self.key_path.with_suffix(".pub").read_text(encoding="utf-8").strip()

    def _run(self, command: list[str], timeout: int = 1800) -> str:
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            raise BackupError(f"{command[0]} is not installed here.") from None
        except subprocess.TimeoutExpired:
            raise BackupError("Your own server took too long to answer.") from None
        if done.returncode:
            lines = [line for line in done.stderr.splitlines() if line.strip() and not line.startswith("Warning: Permanently added")]
            raise BackupError(f"Your own server refused: {(lines or ['no reason given'])[0][:160]}")
        return done.stdout

    def _rsync(self, *args: str) -> str:
        if not self.key_path.exists():
            raise BackupError("No SSH key yet: run `docker compose exec vps-app python -m app.backup ssh-key` once and add it on your server.")
        shell = ["ssh", "-i", str(self.key_path), "-p", str(self._port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "IdentitiesOnly=yes",
                 "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self._dir / 'known_hosts'}"]
        return self._run(["rsync", "--timeout=300", "-e", shlex.join(shell), *args])

    def names(self) -> list[str]:
        listed = self._rsync("--list-only", self._target + "/")
        return sorted(n for line in listed.splitlines() if NAME_RE.match(n := line.rsplit(" ", 1)[-1]))

    def put(self, path: Path) -> None:
        self._rsync("--chmod=F600", str(path), self._target + "/")  # rsync writes beside it and renames: never half a file

    def get(self, name: str, dest: Path) -> None:
        self._rsync(f"{self._target}/{name}", str(dest))

    def delete(self, names: list[str]) -> None:
        names = [n for n in names if NAME_RE.match(n)]
        if not names:
            return
        with tempfile.TemporaryDirectory() as empty:  # "make these, and only these, like an empty folder"
            self._rsync("-r", "--delete", *(f"--include=/{n}" for n in names), "--exclude=*", empty + "/", self._target + "/")

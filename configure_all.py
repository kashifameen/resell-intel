#!/usr/bin/env python3
"""Single-command interactive configurator for Resell Intel UK.

Prompts once (or reads --from-env) for Gemini API key, Discord burner token,
Target Guild ID, domain, optional dashboard password, and Firebase JSON paths;
auto-generates matching cryptographically strong INGEST_SECRET, SESSION_SECRET,
and a private ntfy topic; writes vps-app/.env and lxc-forwarder/.env (chmod 600);
installs google-services.json & firebase-service-account.json; and pushes them
to the RackNerd VPS and Proxmox LXC 104 over SSH.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
VPS_ENV_PATH = ROOT_DIR / "vps-app" / ".env"
VPS_FIREBASE_PATH = ROOT_DIR / "vps-app" / "firebase-service-account.json"
LXC_ENV_PATH = ROOT_DIR / "lxc-forwarder" / ".env"
ANDROID_GOOGLE_SERVICES_PATH = ROOT_DIR / "android-app" / "android" / "app" / "google-services.json"


def _prompt(label: str, *, secret: bool = False, required: bool = True, default: str = "") -> str:
    suffix = f" [{default}]" if default and not secret else ""
    while True:
        if secret:
            val = getpass.getpass(f"{label}{suffix}: ").strip()
        else:
            val = input(f"{label}{suffix}: ").strip()
        if not val and default:
            return default
        if val or not required:
            return val
        print(f"  ! {label} is required.")


def _env_or_prompt(
    env_key: str,
    label: str,
    *,
    from_env: bool,
    secret: bool = False,
    required: bool = True,
    default: str = "",
) -> str:
    if from_env:
        val = os.getenv(env_key, "").strip() or default
        if required and not val:
            print(f"ERROR: Missing required environment variable {env_key}", file=sys.stderr)
            sys.exit(1)
        return val
    return _prompt(label, secret=secret, required=required, default=default)


def _format_env_value(val: str) -> str:
    if any(ch in val for ch in (" ", "#", '"', "'", "$")):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return val


def write_secure_env(path: Path, values: dict[str, str]) -> None:
    lines = [f"{key}={_format_env_value(val)}" for key, val in values.items()]
    content = "\n".join(lines) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    print(f"  $ {' '.join(cmd)}")
    return subprocess.run(cmd, check=check)


def push_to_vps(vps_host: str, vps_remote_dir: str) -> None:
    print(f"\n[VPS] Pushing configs -> {vps_host}:{vps_remote_dir}/ ...")
    _run(["ssh", vps_host, f"mkdir -p {vps_remote_dir}/data"])
    _run(["scp", str(VPS_ENV_PATH), f"{vps_host}:{vps_remote_dir}/.env"])
    _run(["ssh", vps_host, f"chmod 600 {vps_remote_dir}/.env"])
    if VPS_FIREBASE_PATH.is_file():
        _run(["scp", str(VPS_FIREBASE_PATH), f"{vps_host}:{vps_remote_dir}/firebase-service-account.json"])
        _run(["ssh", vps_host, f"chown 1000:1000 {vps_remote_dir}/firebase-service-account.json && chmod 600 {vps_remote_dir}/firebase-service-account.json"])


def push_to_proxmox_lxc(pve_host: str, lxc_id: str, lxc_remote_dir: str) -> None:
    print(f"\n[Proxmox LXC {lxc_id}] Pushing {LXC_ENV_PATH} via {pve_host} -> {lxc_remote_dir}/.env ...")
    tmp_pve_path = f"/tmp/discord-forwarder-{lxc_id}.env"
    _run(["scp", str(LXC_ENV_PATH), f"{pve_host}:{tmp_pve_path}"])
    remote_cmd = (
        f"pct exec {lxc_id} -- mkdir -p {lxc_remote_dir} && "
        f"pct push {lxc_id} {tmp_pve_path} {lxc_remote_dir}/.env --perms 0600 && "
        f"pct exec {lxc_id} -- chown forwarder:forwarder {lxc_remote_dir}/.env && "
        f"rm -f {tmp_pve_path}"
    )
    _run(["ssh", pve_host, remote_cmd])


def main() -> None:
    parser = argparse.ArgumentParser(description="Configure & deploy Resell Intel UK .env & Firebase files.")
    parser.add_argument("--from-env", action="store_true", help="Read values from environment variables instead of prompting.")
    parser.add_argument("--vps-host", default="vps", help="SSH host alias for VPS (default: vps).")
    parser.add_argument("--vps-dir", default="/opt/resell-intel/vps-app", help="Remote VPS app directory.")
    parser.add_argument("--pve-host", default="pve", help="SSH host alias for Proxmox VE (default: pve).")
    parser.add_argument("--lxc-id", default="104", help="Proxmox LXC container ID (default: 104).")
    parser.add_argument("--lxc-dir", default="/opt/discord-forwarder", help="Remote forwarder directory inside LXC.")
    parser.add_argument("--skip-push", action="store_true", help="Only write local files without SSH push.")
    parser.add_argument("--restart", action="store_true", help="Restart VPS Docker container and LXC systemd service after pushing.")
    args = parser.parse_args()

    print("=== Resell Intel UK — Unified Configurator (Firebase FCM + Free ntfy) ===\n")

    gemini_api_key = _env_or_prompt("GEMINI_API_KEY", "Gemini API Key", from_env=args.from_env, secret=True)
    discord_user_token = _env_or_prompt("DISCORD_USER_TOKEN", "Discord Burner User Token", from_env=args.from_env, secret=True)
    target_guild_id = _env_or_prompt(
        "TARGET_GUILD_ID",
        "Target Discord Guild (Server) ID",
        from_env=args.from_env,
        required=False,
        default="1055516302611071027",
    )
    watch_channel_ids = _env_or_prompt(
        "WATCH_CHANNEL_IDS",
        "Watch Channel IDs (comma-separated, blank for all readable)",
        from_env=args.from_env,
        required=False,
    )
    app_domain = _env_or_prompt(
        "APP_DOMAIN",
        "Custom Domain for VPS App",
        from_env=args.from_env,
        default="deals.kashjelly.vip",
    ).replace("https://", "").replace("http://", "").strip("/")

    dashboard_password = _env_or_prompt(
        "DASHBOARD_PASSWORD",
        "Optional Web Dashboard Password (Enter for passwordless 1-tap access)",
        from_env=args.from_env,
        secret=True,
        required=False,
    )
    dashboard_auth_enabled = "true" if (dashboard_password and os.getenv("DASHBOARD_AUTH_ENABLED", "false").lower() == "true") else "false"

    google_services_src = _env_or_prompt(
        "GOOGLE_SERVICES_JSON",
        "Path to downloaded google-services.json (Enter to skip)",
        from_env=args.from_env,
        required=False,
    )
    firebase_admin_src = _env_or_prompt(
        "FIREBASE_ADMIN_JSON",
        "Path to downloaded Firebase Admin service account .json (Enter to skip)",
        from_env=args.from_env,
        required=False,
    )

    default_topic = f"resell-deals-{secrets.token_hex(6)}"
    ntfy_topic = _env_or_prompt(
        "NTFY_TOPIC",
        "Private ntfy topic on notify.kashjelly.vip (Enter to auto-generate)",
        from_env=args.from_env,
        required=False,
        default=default_topic,
    )

    if google_services_src and Path(google_services_src).expanduser().is_file():
        ANDROID_GOOGLE_SERVICES_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(google_services_src).expanduser(), ANDROID_GOOGLE_SERVICES_PATH)
        os.chmod(ANDROID_GOOGLE_SERVICES_PATH, 0o600)
        print(f"Copied google-services.json -> {ANDROID_GOOGLE_SERVICES_PATH}")

    if firebase_admin_src and Path(firebase_admin_src).expanduser().is_file():
        shutil.copy2(Path(firebase_admin_src).expanduser(), VPS_FIREBASE_PATH)
        os.chmod(VPS_FIREBASE_PATH, 0o600)
        print(f"Copied firebase-service-account.json -> {VPS_FIREBASE_PATH} (chmod 600)")

    ingest_secret = secrets.token_urlsafe(36)
    session_secret = secrets.token_urlsafe(48)
    public_base_url = f"https://{app_domain}"

    vps_env = {
        "APP_DOMAIN": app_domain,
        "PUBLIC_BASE_URL": public_base_url,
        "INGEST_SECRET": ingest_secret,
        "DASHBOARD_AUTH_ENABLED": dashboard_auth_enabled,
        "DASHBOARD_PASSWORD": dashboard_password,
        "SESSION_SECRET": session_secret,
        "GEMINI_API_KEY": gemini_api_key,
        "GEMINI_MODEL": "gemini-3.5-flash-lite",
        "GEMINI_REPORT_MODEL": "gemini-4-neon",
        "DEFAULT_MIN_ROI_PCT": "25.0",
        "DEFAULT_MIN_NET_PROFIT_GBP": "15.0",
        "DEFAULT_PLATFORM_FEE_PCT": "13.0",
        "DEFAULT_SHIPPING_GBP": "4.50",
        "DEFAULT_IGNORED_CHANNELS": "general,chat,off-topic,success,feedback,sneakers,trainers,footwear,shoes,football-boots,tickets,concerts,shows,events",
        "FIREBASE_SERVICE_ACCOUNT_PATH": "/app/firebase-service-account.json",
        "NTFY_BASE_URL": "http://ntfy:80",
        "NTFY_PUBLIC_URL": "https://notify.kashjelly.vip",
        "NTFY_TOPIC": ntfy_topic,
        "NTFY_TOKEN": "",
        "TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_CHAT_ID": "",
        "DATABASE_URL": "sqlite:////app/data/resell_intel.db",
        "WORKER_CONCURRENCY": "4",
        "LOG_LEVEL": "INFO",
        # V2 multi-user, Microsoft OAuth & order-email sync
        "ADMIN_EMAIL": os.getenv("ADMIN_EMAIL", f"admin@{app_domain}"),
        "ADMIN_PASSWORD": dashboard_password or secrets.token_urlsafe(16),
        "REGISTRATION_INVITE_CODE": secrets.token_urlsafe(9),
        "MS_CLIENT_ID": os.getenv("MS_CLIENT_ID", ""),
        "MS_CLIENT_SECRET": os.getenv("MS_CLIENT_SECRET", ""),
        "MS_REDIRECT_URI": f"{public_base_url}/auth/microsoft/callback",
        "TOKEN_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
        "INBOUND_EMAIL_SECRET": secrets.token_urlsafe(32),
        "FORWARDING_EMAIL_DOMAIN": os.getenv("FORWARDING_EMAIL_DOMAIN", "orders.kashjelly.vip"),
        "MAIL_POLL_MINUTES": "15",
    }

    lxc_env = {
        "DISCORD_USER_TOKEN": discord_user_token,
        "TARGET_GUILD_ID": target_guild_id,
        "WATCH_CHANNEL_IDS": watch_channel_ids,
        "VPS_INGEST_URL": f"{public_base_url}/api/ingest",
        "INGEST_SECRET": ingest_secret,
        "LOG_LEVEL": "INFO",
    }

    write_secure_env(VPS_ENV_PATH, vps_env)
    write_secure_env(LXC_ENV_PATH, lxc_env)
    print(f"\nWrote {VPS_ENV_PATH} (chmod 600)")
    print(f"Wrote {LXC_ENV_PATH} (chmod 600)")
    print(f"Private ntfy subscribe URL: https://notify.kashjelly.vip/{ntfy_topic}")
    print("Generated matching cryptographically strong INGEST_SECRET and SESSION_SECRET.")

    if not args.skip_push:
        push_to_vps(args.vps_host, args.vps_dir)
        push_to_proxmox_lxc(args.pve_host, args.lxc_id, args.lxc_dir)

        if args.restart:
            print("\n[VPS] Rebuilding and starting vps-app container...")
            _run([
                "ssh",
                args.vps_host,
                f"cd {args.vps_dir} && docker compose up -d --build",
            ])
            print(f"\n[Proxmox LXC {args.lxc_id}] Enabling and restarting discord-forwarder.service...")
            _run([
                "ssh",
                args.pve_host,
                f"pct exec {args.lxc_id} -- systemctl enable --now discord-forwarder && "
                f"pct exec {args.lxc_id} -- systemctl restart discord-forwarder",
            ])

    print("\nDone! Configuration complete.")


if __name__ == "__main__":
    main()

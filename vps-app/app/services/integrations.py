"""Admin-managed integration keys, encrypted in SQLite and layered over .env without a redeploy.

The values are written into the shared Settings object, so everything that reads `settings.gemini_api_key`,
`settings.microsoft_configured` and so on sees them straight away. Clearing a value falls back to .env.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import IntegrationSecret, OAuthMailAccount
from app.protect import made_secret_file
from app.security import TokenCipher

logger = logging.getLogger("resell-intel.integrations")


@dataclass(frozen=True)
class IntegrationField:
    key: str
    label: str
    secret: bool
    help: str


INTEGRATION_FIELDS: tuple[IntegrationField, ...] = (
    IntegrationField("gemini_api_key", "Gemini API key", True, "Google AI Studio → Get API key. It reads Scan photos, order emails and draw posts."),
    IntegrationField("ms_client_id", "Microsoft app (client) ID", False, "Entra app registration → Overview → Application (client) ID."),
    IntegrationField("ms_client_secret", "Microsoft client secret", True, "Entra app → Certificates & secrets → New client secret → copy the Value."),
    IntegrationField("ms_redirect_uri", "Microsoft redirect URI", False, "Must match the Web redirect URI registered in Entra exactly."),
    IntegrationField("compsapi_key", "CompsAPI key (eBay sold prices)", True, "compsapi.com → Get a free key (100 searches a month, no card). Saving it runs a quick test on six products."),
    IntegrationField("telegram_bot_token", "Telegram bot token", True, "Optional alerts in Telegram: message @BotFather, send /newbot, and paste the token it gives you."),
    IntegrationField("telegram_chat_id", "Telegram chat ID", False, "Your chat with the bot (send it a message first, then look up your id with @userinfobot)."),
    IntegrationField("discord_webhook_url", "Discord webhook for alerts", True, "Optional alerts in your own Discord server: channel → Edit → Integrations → Webhooks → New webhook → Copy URL."),
    IntegrationField("second_server", "Second Discord server to compare", False, "The name of a second server your Discord reader's account has joined. Its posts are counted and compared with the main one. They become deals only while the main one sends nothing (a switch under Deal sources). Another name starts a new count. Clear it to stop."),
    IntegrationField("reddit_client_id", "Reddit app ID", False, "Optional Reddit deals: reddit.com/prefs/apps → create app → type 'script'. The ID is under the app's name."),
    IntegrationField("reddit_client_secret", "Reddit app secret", True, "The 'secret' shown on the same Reddit app. Reddit is only read once both are set."),
    IntegrationField("affiliate_feed_urls", "Affiliate product feed addresses", True, "Optional: Awin → Toolbox → Create-a-Feed → pick the shop, CSV, gzip, and tick merchant_deep_link and "
                     "rrp_price. Paste the address; for several, put a space between them. Then switch the feeds on under Deal sources."),
    IntegrationField("inbound_email_secret", "Inbound email webhook secret", True, "Only for an external email router (X-Webhook-Secret). Not needed for the built-in receiver."),
)
FIELD_KEYS = {f.key for f in INTEGRATION_FIELDS}


def _cipher(settings: Settings) -> TokenCipher:
    return TokenCipher(settings.token_encryption_key, settings.session_secret)


def reseal(session_factory: sessionmaker[Session], settings: Settings) -> int:
    """Keys and mailbox tokens that were saved under an earlier secret, saved again under today's. Without this, giving .env a
    real SESSION_SECRET (or having one made) would switch off everything set on the Settings page."""
    file = made_secret_file(settings)
    earlier = [settings.session_secret, settings.session_secret_was, file.read_text().strip() if file and file.is_file() else "",
               Settings.model_fields["session_secret"].default, "replace_with_generated_session_secret"]
    now, old, done = _cipher(settings), [TokenCipher("", secret) for secret in dict.fromkeys([*filter(None, earlier), ""])], 0  # "": .env had it empty
    with session_factory() as db:
        for table, columns in ((IntegrationSecret, ("value_encrypted",)), (OAuthMailAccount, ("encrypted_access_token", "encrypted_refresh_token"))):
            for row in db.execute(select(table)).scalars():
                for column in columns:
                    sealed = getattr(row, column)
                    if sealed and not now.decrypt(sealed) and (value := next(filter(None, (cipher.decrypt(sealed) for cipher in old)), "")):
                        setattr(row, column, now.encrypt(value))
                        done += 1
        db.commit()
    if done:
        logger.warning("%d saved keys were still under an earlier SESSION_SECRET. They are now under today's.", done)
    return done


def capture_env_defaults(settings: Settings) -> dict[str, str]:
    return {key: str(getattr(settings, key, "") or "") for key in FIELD_KEYS}


def load_overrides(session_factory: sessionmaker[Session], settings: Settings) -> dict[str, str]:
    cipher = _cipher(settings)
    with session_factory() as db:
        rows = db.execute(select(IntegrationSecret)).scalars().all()
    out: dict[str, str] = {}
    for row in rows:
        if row.key in FIELD_KEYS:
            value = cipher.decrypt(row.value_encrypted)
            if value:
                out[row.key] = value
            else:
                logger.warning("Integration key %s could not be decrypted (SESSION_SECRET/TOKEN_ENCRYPTION_KEY changed?)", row.key)
    return out


def apply_overrides(session_factory: sessionmaker[Session], settings: Settings, env_defaults: dict[str, str]) -> dict[str, str]:
    """Write DB overrides (or the .env value when none) onto the live Settings. Returns the overrides."""
    overrides = load_overrides(session_factory, settings)
    for key in FIELD_KEYS:
        setattr(settings, key, overrides.get(key, env_defaults.get(key, "")))
    return overrides


def save_integrations(
    session_factory: sessionmaker[Session], settings: Settings, updates: dict[str, str], clear: set[str]
) -> list[str]:
    """Upsert non-blank updates and delete cleared keys. Returns the changed key names (never values)."""
    cipher = _cipher(settings)
    changed: list[str] = []
    with session_factory() as db:
        for key in clear & FIELD_KEYS:
            row = db.get(IntegrationSecret, key)
            if row is not None:
                db.delete(row)
                changed.append(key)
        for key, value in updates.items():
            value = (value or "").strip()
            if key not in FIELD_KEYS or not value or key in clear:
                continue
            row = db.get(IntegrationSecret, key)
            if row is None:
                row = IntegrationSecret(key=key)
                db.add(row)
            row.value_encrypted = cipher.encrypt(value)
            changed.append(key)
        db.commit()
    return changed


def integration_status(settings: Settings, overrides: dict[str, str], env_defaults: dict[str, str]) -> list[dict]:
    """Per field: whether it is set and where the value comes from. Secret values are never returned."""
    rows = []
    for f in INTEGRATION_FIELDS:
        current = str(getattr(settings, f.key, "") or "")
        source = "site" if f.key in overrides else ("env" if env_defaults.get(f.key) else "")
        rows.append(
            {
                "key": f.key,
                "label": f.label,
                "help": f.help,
                "secret": f.secret,
                "is_set": bool(current),
                "source": source,
                "display": "" if f.secret else current,
            }
        )
    return rows

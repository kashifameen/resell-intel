"""Forwarded-receipt inbox: <token>@orders.kashjelly.vip works with any mail provider, with no OAuth app.

Two ways in, one pipeline:
  * Built-in SMTP receiver (aiosmtpd, on the app's event loop). The compose "mail" profile publishes it on :25.
  * POST /api/inbound-email/{token}, for an external email-routing service such as Cloudflare Email Workers.
Gmail's "confirm forwarding" email is caught and its code is shown on /settings, never imported.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import User
from app.services.order_importer import ImportResult, InboundEmail, OrderEmailExtractor, html_to_text, import_email
from app.services.user_state import utcnow

logger = logging.getLogger("resell-intel.inbound-mail")

GMAIL_VERIFY_SENDERS = {"forwarding-noreply@google.com"}
VERIFY_SUBJECT_RE = re.compile(r"forwarding confirmation|confirm (?:your )?forwarding|verify (?:your )?forwarding", re.I)
CODE_RE = re.compile(r"confirmation code:\s*(\d{6,12})", re.I)
SUBJECT_CODE_RE = re.compile(r"\(#(\d{6,12})\)")
LINK_RE = re.compile(r"https://(?:mail-settings\.google\.com|mail\.google\.com|isolated\.mail\.google\.com)/mail/[^\s\"'<>]+")
TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{3,63}$")


@dataclass
class ForwardingVerification:
    code: str
    link: str
    sender: str


def detect_forwarding_verification(sender: str, subject: str, body: str) -> ForwardingVerification | None:
    """Gmail (and similar) send a code to a new forwarding address before they will forward to it."""
    addr = parseaddr(sender)[1].lower()
    if addr not in GMAIL_VERIFY_SENDERS and not VERIFY_SUBJECT_RE.search(subject or ""):
        return None
    code_match = CODE_RE.search(body or "") or SUBJECT_CODE_RE.search(subject or "")
    link_match = LINK_RE.search(body or "")
    if not code_match and not link_match:
        return None
    return ForwardingVerification(
        code=code_match.group(1) if code_match else "", link=link_match.group(0) if link_match else "", sender=addr
    )


def message_text(msg: EmailMessage) -> str:
    """Prefer text/plain; fall back to stripped HTML."""
    plain = msg.get_body(preferencelist=("plain",))
    if plain is not None:
        try:
            text = plain.get_content()
            if text and text.strip():
                return text
        except (LookupError, UnicodeDecodeError):
            pass
    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        try:
            return html_to_text(html.get_content())
        except (LookupError, UnicodeDecodeError):
            return ""
    return ""


def fallback_message_id(sender: str, subject: str, body: str) -> str:
    digest = hashlib.sha256(f"{sender}|{subject}|{body[:2000]}".encode("utf-8")).hexdigest()[:24]
    return f"<fwd-{digest}@inbound>"


async def handle_inbound_for_user(
    session_factory: sessionmaker[Session],
    extractor: OrderEmailExtractor,
    user_id: int,
    *,
    sender: str,
    subject: str,
    body: str,
    message_id: str = "",
) -> ImportResult | ForwardingVerification:
    """Record a forwarding-verification code, or import the receipt into the user's ledger."""
    verification = detect_forwarding_verification(sender, subject, body)
    with session_factory() as db:
        user = db.get(User, user_id)
        if user is None:
            return ImportResult()
        user.last_inbound_at = utcnow()
        if verification is not None:
            user.forwarding_verification = json.dumps(verification.__dict__)
            user.forwarding_verification_at = utcnow()
        db.commit()
    if verification is not None:
        logger.info("Stored forwarding verification code for user %s (from %s)", user_id, verification.sender)
        return verification
    return await import_email(
        session_factory,
        user_id,
        InboundEmail(
            internet_message_id=(message_id or "").strip() or fallback_message_id(sender, subject, body),
            subject=subject,
            sender=sender,
            body_text=body,
        ),
        extractor,
        source="email",
    )


def _user_id_for_rcpt(session_factory: sessionmaker[Session], address: str, domain: str) -> int | None:
    local, _, rcpt_domain = (address or "").strip().lower().rpartition("@")
    local = local.split("+", 1)[0]  # allow token+anything@
    if not local or rcpt_domain != domain.lower() or not TOKEN_RE.match(local):
        return None
    with session_factory() as db:
        return db.execute(select(User.id).where(User.forwarding_token == local)).scalar_one_or_none()


TRY_AGAIN_AFTER = (60, 900, 4 * 3600, 24 * 3600, 48 * 3600)  # seconds


class ForwardedReceiptHandler:
    """aiosmtpd handler: accept mail only for existing users' forwarding addresses (never an open relay)."""

    MAX_RECIPIENTS = 5

    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, extractor: OrderEmailExtractor) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.extractor = extractor
        self._tasks: set[asyncio.Task] = set()
        self._waiting = 0
        self.stats = {"accepted": 0, "unknown_address": 0}

    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):  # noqa: N802 (aiosmtpd API)
        if len(envelope.rcpt_tos) >= self.MAX_RECIPIENTS:
            return "452 4.5.3 Too many recipients"
        user_id = _user_id_for_rcpt(self.session_factory, address, self.settings.forwarding_email_domain)
        if user_id is None:
            self.stats["unknown_address"] += 1
            return "550 5.1.1 No such mailbox"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):  # noqa: N802 (aiosmtpd API)
        raw = envelope.original_content or envelope.content or b""
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "replace")
        msg = message_from_bytes(raw, policy=policy.default)
        sender = str(msg.get("From", "") or envelope.mail_from or "")
        subject = str(msg.get("Subject", "") or "")
        message_id = str(msg.get("Message-ID", "") or "")
        body = message_text(msg)
        for rcpt in envelope.rcpt_tos:
            user_id = _user_id_for_rcpt(self.session_factory, rcpt, self.settings.forwarding_email_domain)
            if user_id is None:
                continue
            # Reply 250 straight away; Gemini extraction runs in the background so the sending server isn't kept waiting
            task = asyncio.create_task(self._process(user_id, sender, subject, body, message_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        self.stats["accepted"] += 1
        return "250 2.0.0 Message accepted"

    def _again(self, tries: int, mail: tuple) -> None:
        """The sender was told it has arrived, so a mail that could not be read is ours to try again."""
        if tries < len(TRY_AGAIN_AFTER) and self._waiting < 50:
            self._waiting += 1

            def go() -> None:
                self._waiting -= 1
                task = asyncio.create_task(self._process(*mail, tries=tries + 1))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

            asyncio.get_running_loop().call_later(TRY_AGAIN_AFTER[tries], go)
        else:
            self.stats["given_up"] = self.stats.get("given_up", 0) + 1
            logger.error("A forwarded email of user %s could not be read and is given up", mail[0])

    async def _process(self, user_id: int, sender: str, subject: str, body: str, message_id: str, tries: int = 0) -> None:
        mail = (user_id, sender, subject, body, message_id)
        try:
            result = await handle_inbound_for_user(
                self.session_factory, self.extractor, user_id, sender=sender, subject=subject, body=body, message_id=message_id
            )
            if isinstance(result, ImportResult):
                logger.info(
                    "Inbound receipt for user %s: %s purchase(s), %s ledger row(s)", user_id, result.purchases, result.ledger_rows
                )
                if result.failed:
                    self._again(tries, mail)
        except Exception:
            logger.exception("Failed to process inbound email for user %s", user_id)
            self._again(tries, mail)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


class InboundSMTPServer:
    """Runs aiosmtpd on the app's own event loop (shares the DB session factory and Gemini client)."""

    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, extractor: OrderEmailExtractor) -> None:
        self.settings = settings
        self.handler = ForwardedReceiptHandler(session_factory, settings, extractor)
        self._server: asyncio.base_events.Server | None = None

    def status(self) -> dict:
        """For /health: how many forwarded emails arrived since restart, and when any user last received one."""
        from sqlalchemy import func, select

        from app.models import User

        with self.handler.session_factory() as db:
            last = db.execute(select(func.max(User.last_inbound_at))).scalar()
        return {"since_restart": dict(self.handler.stats), "last_received_at": last.isoformat() if last else None}

    @property
    def port(self) -> int | None:
        if self._server is None or not self._server.sockets:
            return None
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        if not self.settings.smtp_inbound_enabled or self._server is not None:
            return
        from aiosmtpd.smtp import SMTP

        limit = max(1, self.settings.smtp_inbound_max_mb) * 1024 * 1024
        loop = asyncio.get_running_loop()
        try:
            self._server = await loop.create_server(
                lambda: SMTP(
                    self.handler,
                    hostname=self.settings.forwarding_email_domain,
                    data_size_limit=limit,
                    enable_SMTPUTF8=True,
                    ident="Resell Intel receipts",
                ),
                host=self.settings.smtp_inbound_host,
                port=self.settings.smtp_inbound_port,
            )
        except OSError as exc:
            logger.warning("Inbound SMTP disabled: cannot bind %s:%s (%s)", self.settings.smtp_inbound_host, self.settings.smtp_inbound_port, exc)
            self._server = None
            return
        logger.info("Inbound SMTP receiver listening on %s:%s for *@%s", self.settings.smtp_inbound_host, self.port, self.settings.forwarding_email_domain)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        await self.handler.drain()

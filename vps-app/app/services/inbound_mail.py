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
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import User
from app.services import auction_mail, mail_queue
from app.services.order_importer import ImportResult, InboundEmail, already_read, html_to_text, storable
from app.services.order_lines import says_a_price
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
    """The plain part when it says something about prices, or the HTML one does not either. Some shops' plain part is only "Your e-mail
    program cannot show this message" or "Free delivery when you spend £30", and the order is in the HTML."""
    def part(kind: str) -> str:
        body = msg.get_body(preferencelist=(kind,))
        try:
            return (body.get_content() or "") if body is not None else ""
        except (LookupError, UnicodeDecodeError):
            return ""

    plain = part("plain")
    if plain.strip() and says_a_price(plain) > 1:
        return plain
    page = html_to_text(part("html"))
    return page if page and (says_a_price(page) > says_a_price(plain) or not plain.strip()) else plain


def message_page(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("html",))
    try:
        return (part.get_content() or "") if part is not None else ""
    except (LookupError, UnicodeDecodeError):
        return ""


def message_date(msg: EmailMessage) -> datetime | None:
    """When it was sent, in UTC: the database keeps no zone. From the header as it came, because the e-mail package turns eBay's old
    "GMT-07:00" into "no zone known"."""
    said = next((" ".join(str(v).split()) for k, v in msg.raw_items() if k.lower() == "date"), "")
    try:
        sent = parsedate_to_datetime(re.sub(r"\b(?:GMT|UTC)\s?([+-]\d{2}):?(\d{2})\b", r"\1\2", said[:200]))
        return sent.astimezone(timezone.utc) if sent.tzinfo else sent.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def fallback_message_id(sender: str, subject: str, body: str) -> str:
    digest = hashlib.sha256(f"{sender}|{subject}|{body[:2000]}".encode("utf-8")).hexdigest()[:24]
    return f"<fwd-{digest}@inbound>"


def take_in(
    session_factory: sessionmaker[Session],
    user_id: int,
    *,
    sender: str,
    subject: str,
    body: str,
    message_id: str = "",
    page: str = "",
    sent_at: datetime | None = None,
) -> ImportResult | ForwardingVerification | int | None:
    """Record a forwarding-verification code, or put the receipt in the queue: its number there, to be read straight away. None when
    there is no room, so that the sender keeps it. ``page``: its HTML, which has the links of an eBay saved-search e-mail; one of those
    goes to the auctions list instead, without any AI."""
    sender, subject, body, message_id = map(storable, (sender, subject, body, message_id))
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
    email = InboundEmail(internet_message_id=(message_id or "").strip()[:512] or fallback_message_id(sender, subject, body), subject=subject, sender=sender,
                         body_text=body, received_at=datetime.now(timezone.utc))
    if already_read(session_factory, user_id, email.internet_message_id):
        return ImportResult(skipped_duplicates=1)
    new = auction_mail.take(session_factory, user_id, sender=sender, subject=subject, body=storable(page) or body, message_id=email.internet_message_id, received=sent_at)
    if new is not None:
        return ImportResult(processed=1, auctions=new)
    return mail_queue.keep(session_factory, user_id, email, tries=0, wait=mail_queue.BEING_READ)


def _user_id_for_rcpt(session_factory: sessionmaker[Session], address: str, domain: str) -> int | None:
    local, _, rcpt_domain = (address or "").strip().lower().rpartition("@")
    local = local.split("+", 1)[0]  # allow token+anything@
    if not local or rcpt_domain != domain.lower() or not TOKEN_RE.match(local):
        return None
    with session_factory() as db:
        return db.execute(select(User.id).where(User.forwarding_token == local)).scalar_one_or_none()


class ForwardedReceiptHandler:
    """aiosmtpd handler: accept mail only for existing users' forwarding addresses (never an open relay)."""

    MAX_RECIPIENTS = 5

    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, queue: mail_queue.MailQueue) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.queue = queue
        self._tasks: set[asyncio.Task] = set()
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
        body, page, sent_at = message_text(msg), message_page(msg), message_date(msg)
        full = False
        for rcpt in envelope.rcpt_tos:
            user_id = _user_id_for_rcpt(self.session_factory, rcpt, self.settings.forwarding_email_domain)
            if user_id is None:
                continue
            try:
                kept = take_in(self.session_factory, user_id, sender=sender, subject=subject, body=body, message_id=message_id, page=page, sent_at=sent_at)
            except Exception:
                logger.exception("A forwarded email of user %s could not be stored", user_id)
                return "451 4.3.0 Could not be stored just now, please try again later"
            full = full or kept is None
            if isinstance(kept, int):
                # Stored, so reply 250 straight away; Gemini reads it in the background and the sending server isn't kept waiting
                task = asyncio.create_task(self.queue.read(kept, first=True))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        if full:
            return "452 4.2.2 Too many emails waiting to be read, please try again later"
        self.stats["accepted"] += 1
        return "250 2.0.0 Message accepted"

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


class InboundSMTPServer:
    """Runs aiosmtpd on the app's own event loop (shares the DB session factory and the queue)."""

    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, queue: mail_queue.MailQueue) -> None:
        self.settings = settings
        self.handler = ForwardedReceiptHandler(session_factory, settings, queue)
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

"""Order e-mails that could not be read yet, kept in the database so that a restart loses none of them.

The sender of a forwarded e-mail was told it has arrived, and a mailbox is only read from where the last look ended, so this copy is
the one that gets tried again. It goes the moment the e-mail is read. One that never works leaves its subject in Settings, so that
the order can be logged by hand.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models import LedgerEntry, User, WaitingEmail

logger = logging.getLogger("resell-intel.mail-queue")

TRY_AGAIN_AFTER = tuple(timedelta(seconds=s) for s in (60, 900, 4 * 3600, 24 * 3600, 48 * 3600))
UNPAID_AGAIN_AFTER = timedelta(hours=6)  # the AI allowance is used up: no try is counted, and asking costs nothing
KEPT_FOR = timedelta(days=40)  # the allowance starts again each month
SHOWN_FOR = timedelta(days=30)  # how long the subject of one that is given up stays in Settings
BEING_READ = timedelta(minutes=10)  # not taken twice; one that was being read when the app stopped is taken again after this
MOST = 200  # for one user
LONGEST = 20_000  # letters of the text; the reader looks at the first 14,000
LOOK = "look:"  # before the Message-ID of an order that is in the ledger, but whose lines do not add up to its total


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(at: datetime | None) -> datetime:
    at = at or _now()
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def is_kept(session_factory: sessionmaker[Session], user_id: int, message_id: str) -> bool:
    """Here already, waiting or given up: not to be read (and paid for) by another way in."""
    with session_factory() as db:
        return db.scalar(select(WaitingEmail.id).where(WaitingEmail.user_id == user_id, WaitingEmail.internet_message_id == message_id[:512])) is not None


def keep(session_factory: sessionmaker[Session], user_id: int, email, *, tries: int = 1, wait: timedelta | None = None) -> int | None:
    """Keep an e-mail for another try. None when this user has too many waiting, so that whoever holds the original keeps it."""
    row = WaitingEmail(user_id=user_id, internet_message_id=email.internet_message_id.strip()[:512], sender=(email.sender or "")[:300], subject=(email.subject or "")[:300],
                       body=(email.body_text or "")[:LONGEST], received_at=_aware(email.received_at), tries=tries, next_try_at=_now() + (wait or TRY_AGAIN_AFTER[0]))
    with session_factory() as db:
        if (known := db.scalar(select(WaitingEmail.id).where(WaitingEmail.user_id == user_id, WaitingEmail.internet_message_id == row.internet_message_id))) is not None:
            return known
        if db.scalar(select(func.count(WaitingEmail.id)).where(WaitingEmail.user_id == user_id, WaitingEmail.next_try_at.is_not(None))) >= MOST:
            return None
        db.add(row)
        try:
            db.commit()
        except IntegrityError:  # the same one, at the same moment
            db.rollback()
            return db.scalar(select(WaitingEmail.id).where(WaitingEmail.user_id == user_id, WaitingEmail.internet_message_id == row.internet_message_id))
        return row.id


def ask_for_a_look(db: Session, user_id: int, email, what: str) -> None:
    """The order was read and logged, but its prices or quantities may be wrong: say so where the orders that were never read are named.
    The caller commits."""
    db.add(WaitingEmail(user_id=user_id, internet_message_id=f"{LOOK}{email.internet_message_id.strip()}"[:512], sender=(email.sender or "")[:300], subject=what[:300],
                        body="", received_at=_aware(email.received_at), tries=1, next_try_at=None, given_up_at=_now()))


def subjects(db: Session, user_id: int) -> dict[str, list]:
    """For the user's Settings page: the subjects of what is still being tried, and the e-mails to be logged by hand (or to be checked,
    when they are ``logged`` already)."""
    rows = db.execute(select(WaitingEmail.id, WaitingEmail.internet_message_id, WaitingEmail.subject, WaitingEmail.sender, WaitingEmail.received_at, WaitingEmail.next_try_at, WaitingEmail.tries)
                      .where(WaitingEmail.user_id == user_id).order_by(WaitingEmail.received_at.desc())).all()
    named = [(r.subject.strip() or "(no subject)", r) for r in rows]
    return {"waiting": [s for s, r in named if r.next_try_at is not None and r.tries],
            "given_up": [{"id": r.id, "subject": s, "sender": (r.sender.split("<")[0].strip(' "') or r.sender.strip(" <>"))[:60], "day": f"{_aware(r.received_at):%-d %b}",
                          "logged": r.internet_message_id.startswith(LOOK)}
                         for s, r in named if r.next_try_at is None]}


def to_check(db: Session, user_id: int) -> dict[str, Any]:
    """For the Ledger and Holdings pages: the orders whose prices do not add up, where to put each right, and the ids of their lines."""
    orders = [m for m in subjects(db, user_id)["given_up"] if m["logged"]]
    if not orders:
        return {"orders": [], "lines": set()}
    mails = {message.removeprefix(LOOK): number for number, message in db.execute(
        select(WaitingEmail.id, WaitingEmail.internet_message_id).where(WaitingEmail.user_id == user_id, WaitingEmail.internet_message_id.startswith(LOOK)))}
    lines: dict[int, list[tuple[bool, int]]] = {}
    for number, message, sold_at in db.execute(select(LedgerEntry.id, LedgerEntry.internet_message_id, LedgerEntry.sold_at)
                                               .where(LedgerEntry.user_id == user_id, LedgerEntry.internet_message_id.is_not(None))):
        order_id = mails.get(message) or mails.get(re.sub(r"#\d+$", "", message))  # the second product of an order has "#1" behind it
        if order_id:
            lines.setdefault(order_id, []).append((sold_at is not None, number))
    for order in orders:
        sold, first = min(lines.get(order["id"], [(True, 0)]))
        order["link"] = f"/holdings#holding-{first}" if not sold else f"/ledger#ledger-{first}" if first else ""
    return {"orders": orders, "lines": {number for found in lines.values() for _, number in found}}


def forget_given_up(db: Session, user_id: int, ids: list[int]) -> None:
    """Only those the user was shown: another may have been given up since the page was opened."""
    for start in range(0, len(ids), 500):
        db.execute(delete(WaitingEmail).where(WaitingEmail.user_id == user_id, WaitingEmail.next_try_at.is_(None), WaitingEmail.id.in_(ids[start:start + 500])))
    db.commit()


class MailQueue:
    """Reads what is due once a minute."""

    def __init__(self, session_factory: sessionmaker[Session], extractor) -> None:
        self.session_factory, self.extractor = session_factory, extractor
        self._task: asyncio.Task | None = None
        self._reading: set[int] = set()

    async def read(self, row_id: int, *, first: bool = False):
        """Read one e-mail now. The answer is import_email's; None when it is not read: somebody is at it, it is not waiting any more,
        or it has had its ``first`` try (a sender who delivers it once more must not cost another)."""
        if row_id in self._reading:
            return None
        self._reading.add(row_id)
        try:
            return await self._read(row_id, first)
        finally:
            self._reading.discard(row_id)

    async def _read(self, row_id: int, first: bool):
        from app.services.order_importer import ImportResult, InboundEmail, import_email

        with self.session_factory() as db:
            row = db.get(WaitingEmail, row_id)
            if row is None or row.next_try_at is None or first and row.tries:
                return None
            if db.get(User, row.user_id) is None:
                db.delete(row)
                db.commit()
                return None
            row.next_try_at = _now() + BEING_READ
            user_id, email = row.user_id, InboundEmail(row.internet_message_id, row.subject, row.sender, row.body, _aware(row.received_at))
            db.commit()
        try:
            result = await import_email(self.session_factory, user_id, email, self.extractor)
        except Exception:
            logger.exception("An order email of user %s could not be imported", user_id)
            result = ImportResult(failed=1)
        with self.session_factory() as db:
            if (row := db.get(WaitingEmail, row_id)) is None:
                return result
            if not result.failed:
                db.delete(row)
            elif result.unpaid and _now() - _aware(row.received_at) < KEPT_FOR:
                row.next_try_at = _now() + UNPAID_AGAIN_AFTER
                row.tries = max(row.tries, 1)  # it has been tried, so Settings says that it waits
            elif not result.unpaid and row.tries < len(TRY_AGAIN_AFTER):
                row.next_try_at = _now() + TRY_AGAIN_AFTER[row.tries]
                row.tries += 1
            else:
                row.next_try_at, row.body, row.given_up_at = None, "", _now()
                logger.error("An order email of user %s could not be read and is given up", user_id)
            db.commit()
        return result

    async def read_due(self) -> None:
        with self.session_factory() as db:
            db.execute(delete(WaitingEmail).where(WaitingEmail.next_try_at.is_(None), WaitingEmail.given_up_at < _now() - SHOWN_FOR))
            db.commit()
            due = list(db.scalars(select(WaitingEmail.id).where(WaitingEmail.next_try_at <= _now()).order_by(WaitingEmail.next_try_at).limit(50)))
        for row_id in due:
            await self.read(row_id)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="mail-queue")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await self.read_due()
            except Exception:
                logger.exception("The waiting order emails could not be read")

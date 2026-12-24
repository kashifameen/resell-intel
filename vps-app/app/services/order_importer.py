"""Order email import: Microsoft Graph polling + forwarding-webhook receipts -> per-user HMRC ledger."""

from __future__ import annotations

import asyncio
import difflib
import html as html_lib
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from google.genai import types
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Deal, LedgerEntry, OAuthMailAccount, ProcessedEmail, User, UserDealState
from app.security import TokenCipher
from app.services import mail_queue, microsoft
from app.services.ai_budget import AIBudgetExceeded
from app.services.lego import is_lego_set, number_in
from app.services.purchase_match import is_of
from app.services.research import extract_json_object

logger = logging.getLogger("resell-intel.orders")

TAG_RE = re.compile(r"<[^<>]+>")
WS_RE = re.compile(r"\s+")
ANSWER_WITHIN = 60  # seconds for the AI: a connection that died without a word must not hold up the e-mails behind it
READ_WITHIN = 90  # ... and for the whole reading of one e-mail
SAME_ORDER_WITHIN = timedelta(days=180)  # a pre-order's receipt can come months after its confirmation; later the shop may use the number again
NEW_AT_ONCE = 200  # e-mails of a mailbox read in one go
MOST_PAGES = 400  # of 50 each: more than a mailbox takes in in two hours
# Words that say nothing about which product it is
_FILLER = frozenset("the a an and with for of in by new brand sealed genuine official set toy x qty uk".split())


def storable(text: str) -> str:
    """Half an emoji, where a subject was cut, is no letter that the database takes."""
    return (text or "").encode("utf-8", "replace").decode()


@dataclass
class InboundEmail:
    internet_message_id: str
    subject: str
    sender: str
    body_text: str
    received_at: datetime | None = None

    def __post_init__(self) -> None:
        self.internet_message_id, self.subject, self.sender, self.body_text = map(storable, (self.internet_message_id, self.subject, self.sender, self.body_text))


@dataclass
class ImportResult:
    processed: int = 0
    purchases: int = 0
    ledger_rows: int = 0
    matched_deals: int = 0
    skipped_duplicates: int = 0
    failed: int = 0  # could not be read this time
    unpaid: bool = False  # ... because the AI allowance is used up, which is not the e-mail's fault


def _without_code(raw: str) -> str:
    """The mail without its <script> and <style> blocks. One look for each closing tag, and none for a kind that has no more of
    them: a mail made of "<script" over and over used to be read to its end at every single one, which took minutes."""
    out, at, kinds = [], 0, {"script", "style"}
    while kinds:
        start = re.compile(f"<({'|'.join(sorted(kinds))})", re.IGNORECASE).search(raw, at)
        if start is None:
            break
        end = re.compile(rf"</{start.group(1)}\s{{0,20}}>", re.IGNORECASE).search(raw, start.end())
        if end is None:
            kinds.discard(start.group(1).lower())
            continue
        out.append(raw[at:start.start()])
        at = end.end()
    return " ".join([*out, raw[at:]])


def html_to_text(raw_html: str) -> str:
    text = _without_code(raw_html or "")
    text = re.sub(r"(?i)<br\s*/?>|</p>|</tr>|</div>", "\n", text)
    text = TAG_RE.sub(" ", text)
    return WS_RE.sub(" ", html_lib.unescape(text)).strip()


def get_cipher(settings: Settings) -> TokenCipher:
    return TokenCipher(settings.token_encryption_key, settings.session_secret)


class OrderEmailExtractor:
    """Extraction-model reading of retail purchases from receipts (filters bills/takeaways)."""

    def __init__(self, settings: Settings, genai_client: Any | None = None, budget: Any | None = None) -> None:
        self.settings = settings
        self._client = genai_client
        self.budget = budget  # AIBudget: receipts count towards the monthly cap too

    def _get_client(self) -> Any:
        if self._client is None:
            from google import genai

            if not self.settings.gemini_api_key:
                raise RuntimeError("GEMINI_API_KEY is not configured")
            self._client = genai.Client(api_key=self.settings.gemini_api_key, http_options=types.HttpOptions(timeout=ANSWER_WITHIN * 1000))
        return self._client

    async def extract(self, email: InboundEmail) -> dict[str, Any]:
        prompt = f"""You classify UK order-confirmation emails for a retail arbitrage reseller's purchase ledger.
Set "is_retail_purchase": true ONLY for a confirmed purchase of physical goods intended for resale from a retailer or
marketplace (e.g. Argos, Currys, John Lewis, Amazon UK, Smyths, LEGO, Pokemon Center, Vinted purchase, eBay purchase).
Set it to false for: utility/phone/broadband bills, council tax, subscriptions (Netflix, Spotify, Prime), food delivery
and takeaways (Deliveroo, Just Eat, Uber Eats), groceries, travel/tickets, refunds, shipping/dispatch-only notices,
marketing newsletters, and anything that is not a purchase confirmation.
Return ONLY a raw JSON object:
{{"is_retail_purchase": true, "retailer": "Argos", "order_number": "ABC123", "cashback_gbp": 0.0,
  "items": [{{"title": "LEGO Star Wars 75367 Venator", "sku": "75367", "quantity": 1, "unit_price_gbp": 399.99}}]}}

From: {email.sender}
Subject: {email.subject}
Body:
{email.body_text[:6000]}
"""
        client = self._get_client()
        model = self.settings.gemini_extraction_model
        if self.budget is not None:
            self.budget.check(search=False)

        def _call() -> Any:
            return client.models.generate_content(model=model, contents=prompt, config=types.GenerateContentConfig())

        response = await asyncio.to_thread(_call)
        if self.budget is not None:
            self.budget.record(response, searched=False, model=model)
        return extract_json_object(getattr(response, "text", None) or "")


def _match_deal(db: Session, user_id: int, title: str, sku: str, retailer: str, bought_at: datetime) -> Deal | None:
    """Match an imported purchase to a deal the user could see when it was made: SKU first, then fuzzy title (+retailer). An
    e-mail can be read days late, and a cheaper deal posted since then is not the one that was bought."""
    candidates = db.execute(
        select(Deal)
        .where(Deal.ingested_at >= bought_at - timedelta(days=14), Deal.ingested_at <= bought_at + timedelta(hours=1))
        .where((Deal.owner_user_id.is_(None)) | (Deal.owner_user_id == user_id))
        .order_by(Deal.ingested_at.desc())
        .limit(500)
    ).scalars().all()
    sku_clean = (sku or "").strip().lower()
    if sku_clean and sku_clean not in ("n/a", "na", "none"):
        for deal in candidates:
            if deal.sku and deal.sku.strip().lower() == sku_clean:
                return deal
    likely: list[tuple[float, int]] = []
    title_l = (title or "").lower()
    for i, deal in enumerate(candidates):
        ratio = difflib.SequenceMatcher(None, title_l, deal.title.lower()).ratio()
        if retailer and deal.retailer and retailer.lower() in deal.retailer.lower():
            ratio += 0.05
        if ratio >= 0.7:
            likely.append((-ratio, i))
    # "... Booster Bundle" reads much like "... Elite Trainer Box" of the same set, and a LEGO set shares its name with others
    return next((candidates[i] for _, i in sorted(likely) if is_of(title, candidates[i], sku)), None)


def _plain_words(name: str) -> set[str]:
    """Its words, with one spelling for "Pokémon" and "Pokemon", "2 TB" and "2TB", "Men's" and "Mens"."""
    text = "".join(c for c in unicodedata.normalize("NFKD", name.lower()) if not unicodedata.combining(c)).replace("'", "").replace("’", "")
    text = re.sub(r"\b(\d+(?:\.\d+)?)\s+(?=(?:tb|gb|mb|mm|cm|ml|cl|kg|g|l|w|v|mah|inch|pcs|pc|pack)\b)", r"\1", text)
    return set(re.findall(r"\w+", text)) - _FILLER


def _same_line(a: str, b: str) -> bool:
    """One line of one order, read twice: the AI may write the name in another order or leave a small word out. Any other word
    may be another product (Blue and Grey, Disc and Digital), and a purchase too many is seen, but one that is missing is not."""
    if is_lego_set(a) and is_lego_set(b) and (number := number_in(a)):
        return number == number_in(b)
    ours, theirs = _plain_words(a), _plain_words(b)
    return ours == theirs and bool(ours)


def _is_order_number(text: str) -> bool:
    """Not "N/A" or "Unknown", nor the one in the question's example."""
    return any(c.isdigit() for c in text) and text.strip(" #").upper() != "ABC123"


def _copies(db: Session, user_id: int, source: str, retailer: str, order_number: str, bought_at: datetime, items: list[tuple[str, int, float]]) -> set[int]:
    """Which of these (name, how many, price) are in the ledger from another copy of the same e-mail: a mailbox that is read here and
    also forwards its orders sends each with a Message-ID of its own."""
    if not _is_order_number(order_number):
        return set()
    lines: dict[int, list] = {}  # a purchase that was sold in parts is one line again
    for r in db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user_id, LedgerEntry.order_number == order_number, LedgerEntry.source == source).order_by(LedgerEntry.id)):
        bought = r.bought_at if r.bought_at.tzinfo else r.bought_at.replace(tzinfo=timezone.utc)
        if r.retailer.lower() == retailer.lower() and abs(bought - bought_at) <= SAME_ORDER_WITHIN:
            line = lines.setdefault(r.split_from_id or r.id, [r.title, 0, r.actual_buy_gbp])
            line[1] += r.quantity_bought
    found: set[int] = set()
    for same in (lambda a, b: " ".join(a.lower().split()) == " ".join(b.lower().split()), _same_line):  # the very same names first
        for at, (title, qty, price) in enumerate(items):
            if at not in found and (key := next((k for k, (name, held, paid) in lines.items() if held == qty and abs(paid - price) < 0.01 and same(name, title)), None)) is not None:
                del lines[key]
                found.add(at)
    return found


def already_read(session_factory: sessionmaker[Session], user_id: int, message_id: str) -> bool:
    with session_factory() as db:
        return db.scalar(select(ProcessedEmail.id).where(ProcessedEmail.user_id == user_id, ProcessedEmail.internet_message_id == message_id)) is not None


async def import_email(
    session_factory: sessionmaker[Session],
    user_id: int,
    email: InboundEmail,
    extractor: OrderEmailExtractor,
    *,
    source: str = "email",
) -> ImportResult:
    """Dedup by internetMessageId, extract purchases, match deals, and insert ledger rows for the user."""
    result = ImportResult()
    msg_id = (email.internet_message_id or "").strip()
    if not msg_id:
        return result

    if already_read(session_factory, user_id, msg_id):
        result.skipped_duplicates = 1
        return result

    try:
        data = await asyncio.wait_for(extractor.extract(email), READ_WITHIN)
    except Exception as exc:
        logger.warning("Order extraction failed for user %s message %s: %s", user_id, msg_id[:40], exc or type(exc).__name__)
        result.failed, result.unpaid = 1, isinstance(exc, AIBudgetExceeded)  # not marked processed: mail_queue tries it again
        return result

    is_purchase = bool(data.get("is_retail_purchase"))
    items = [i for i in (data.get("items") or []) if isinstance(i, dict)] if is_purchase else []
    retailer = storable(str(data.get("retailer") or "")).strip()[:160]
    order_number = storable(str(data.get("order_number") or "")).strip()[:120]
    try:
        cashback_total = max(float(data.get("cashback_gbp") or 0.0), 0.0)
    except (TypeError, ValueError):
        cashback_total = 0.0

    with session_factory() as db:
        try:
            db.add(
                ProcessedEmail(
                    user_id=user_id,
                    internet_message_id=msg_id,
                    is_purchase=is_purchase and bool(items),
                    subject=email.subject[:300],
                )
            )
            db.flush()
        except IntegrityError:
            db.rollback()
            result.skipped_duplicates = 1
            return result

        result.processed = 1
        if is_purchase and items:
            result.purchases = 1
        bought_at = email.received_at or datetime.now(timezone.utc)
        bought_at = bought_at if bought_at.tzinfo else bought_at.replace(tzinfo=timezone.utc)
        read: list[tuple[str, int, float]] = []
        for item in items:
            try:
                qty = max(int(item.get("quantity") or 1), 1)
                unit_price = max(float(str(item.get("unit_price_gbp") or 0).replace("£", "").replace(",", "")), 0.0)
            except (TypeError, ValueError):
                qty, unit_price = 1, 0.0
            read.append((storable(str(item.get("title") or "")).strip()[:300], qty, unit_price))
        copies = _copies(db, user_id, source, retailer, order_number, bought_at, read)
        for idx, item in enumerate(items):
            title, qty, unit_price = read[idx]
            if not title:
                continue
            if idx in copies:
                result.skipped_duplicates = 1
                continue
            sku = storable(str(item.get("sku") or "")).strip()[:120]
            deal = _match_deal(db, user_id, title, sku, retailer, bought_at)
            if deal is not None:
                result.matched_deals += 1
                state = db.execute(
                    select(UserDealState).where(UserDealState.user_id == user_id, UserDealState.deal_id == deal.id)
                ).scalar_one_or_none()
                if state is None:
                    db.add(UserDealState(user_id=user_id, deal_id=deal.id, status="bought"))
                    db.flush()  # a second item of this order may be of the same deal
                elif state.status in ("new", "watching", "passed"):
                    state.status = "bought"
            db.add(
                LedgerEntry(
                    user_id=user_id,
                    deal_id=deal.id if deal else None,
                    title=title,
                    retailer=retailer or (deal.retailer if deal else ""),
                    sku=sku or (deal.sku if deal and deal.sku != "N/A" else ""),
                    quantity_bought=qty,
                    actual_buy_gbp=round(unit_price, 2),
                    cashback_earned_gbp=round(cashback_total, 2) if idx == 0 else 0.0,
                    order_number=order_number,
                    bought_at=bought_at,
                    source=source,
                    # internetMessageId is unique per user; suffix for multi-item orders
                    internet_message_id=msg_id if idx == 0 else f"{msg_id}#{idx}",
                )
            )
            result.ledger_rows += 1
        db.commit()
    return result


async def ensure_fresh_token(
    session_factory: sessionmaker[Session],
    settings: Settings,
    account_id: int,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Return a valid Graph access token, refreshing (and re-encrypting) it if within 5 minutes of expiry."""
    cipher = get_cipher(settings)
    with session_factory() as db:
        account = db.get(OAuthMailAccount, account_id)
        if account is None:
            raise RuntimeError("Mail account not found")
        expires_at = account.expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        access = cipher.decrypt(account.encrypted_access_token)
        if access and expires_at and expires_at - datetime.now(timezone.utc) > timedelta(minutes=5):
            return access
        refresh = cipher.decrypt(account.encrypted_refresh_token)

    if not refresh:
        raise RuntimeError("No refresh token stored; reconnect Microsoft account.")
    payload = await microsoft.refresh_tokens(settings, refresh_token=refresh, http_client=http_client)
    with session_factory() as db:
        account = db.get(OAuthMailAccount, account_id)
        account.encrypted_access_token = cipher.encrypt(payload.get("access_token", ""))
        if payload.get("refresh_token"):
            account.encrypted_refresh_token = cipher.encrypt(payload["refresh_token"])
        account.expires_at = microsoft.expires_at_from(payload)
        account.last_error = ""
        db.commit()
    return payload.get("access_token", "")


async def fetch_graph_messages(
    settings: Settings,
    access_token: str,
    *,
    since: datetime,
    http_client: httpx.AsyncClient | None = None,
    known: Callable[[str], bool] = lambda message_id: False,
) -> tuple[list[InboundEmail], datetime, bool]:
    """The e-mails since then that are not ``known`` yet, oldest first, up to where they go, and whether that is all of them. After a
    long pause, or behind thousands of others, the rest is read next time: each look gets NEW_AT_ONCE further."""
    params = {
        "$filter": f"receivedDateTime ge {since.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "$select": "internetMessageId,subject,from,body,bodyPreview,receivedDateTime",
        "$orderby": "receivedDateTime asc",
        "$top": "50",
    }
    url: str | None = f"{settings.ms_graph_base_url.rstrip('/')}/me/messages"
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    messages: list[InboundEmail] = []
    seen_until = since
    try:
        pages = 0
        while url and len(messages) < NEW_AT_ONCE and pages < MOST_PAGES:
            resp = await client.get(
                url,
                params=params if pages == 0 else None,
                headers={"Authorization": f"Bearer {access_token}", "Prefer": 'outlook.body-content-type="text"'},
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Graph /me/messages HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            for m in data.get("value", []):
                message_id = storable(str(m.get("internetMessageId") or m.get("id") or ""))
                received = None
                if m.get("receivedDateTime"):
                    try:
                        received = datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00"))
                        seen_until = max(seen_until, received)
                    except (TypeError, ValueError):
                        received = None
                if known(message_id.strip()):
                    continue
                body = m.get("body") or {}
                content = body.get("content") or m.get("bodyPreview") or ""
                if (body.get("contentType") or "").lower() == "html":
                    content = html_to_text(content)
                sender = ((m.get("from") or {}).get("emailAddress") or {})
                messages.append(
                    InboundEmail(
                        internet_message_id=message_id,
                        subject=str(m.get("subject") or ""),
                        sender=f"{sender.get('name', '')} <{sender.get('address', '')}>",
                        body_text=content[:mail_queue.LONGEST],
                        received_at=received,
                    )
                )
            url = data.get("@odata.nextLink")
            pages += 1
    finally:
        if owns:
            await client.aclose()
    return messages, seen_until, not url


async def sync_microsoft_account(
    session_factory: sessionmaker[Session],
    settings: Settings,
    account_id: int,
    extractor: OrderEmailExtractor,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> ImportResult:
    total = ImportResult()
    with session_factory() as db:
        account = db.get(OAuthMailAccount, account_id)
        if account is None:
            return total
        user_id = account.user_id
        last = account.last_synced_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    since = (last - timedelta(hours=1)) if last else now - timedelta(days=14)
    try:
        token = await ensure_fresh_token(session_factory, settings, account_id, http_client=http_client)
        messages, seen_until, all_of_them = await fetch_graph_messages(settings, token, since=since, http_client=http_client, known=lambda message_id: (
            already_read(session_factory, user_id, message_id) or mail_queue.is_kept(session_factory, user_id, message_id)))
    except Exception as exc:
        with session_factory() as db:
            account = db.get(OAuthMailAccount, account_id)
            if account is not None:
                account.last_error = str(exc)[:500]
                db.commit()
        raise

    missed, read_until = [], now if all_of_them else min(now, seen_until)
    for email in messages:
        kept = None
        try:
            r = await import_email(session_factory, user_id, email, extractor)
        except Exception:  # one e-mail must not keep the others out
            logger.exception("An order email of user %s could not be imported", user_id)
            r = ImportResult(failed=1)
        if r.failed:
            total.failed += 1
            try:
                kept = mail_queue.keep(session_factory, user_id, email)
            except Exception:
                logger.exception("An order email of user %s could not be kept", user_id)
            if kept is None:  # far too many wait already: the mailbox keeps this one
                read_until = min(read_until, email.received_at or now)
                missed.append(email.subject[:120])
            continue
        total.processed += r.processed
        total.purchases += r.purchases
        total.ledger_rows += r.ledger_rows
        total.matched_deals += r.matched_deals
        total.skipped_duplicates += r.skipped_duplicates

    with session_factory() as db:
        account = db.get(OAuthMailAccount, account_id)
        if account is not None:
            account.last_synced_at = read_until
            account.last_error = (f"{len(missed)} more email{'s' if len(missed) > 1 else ''} could not be read yet: {', '.join(missed[:5])}" if missed else
                                  "Too many emails arrived at once, so newer orders are not read yet. Forward them, or log them by hand." if not messages and not all_of_them else "")
            db.commit()
    return total


class MailSyncScheduler:
    """Background asyncio task polling every connected Microsoft mailbox every MAIL_POLL_MINUTES."""

    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, extractor: OrderEmailExtractor) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.extractor = extractor
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self._task is None and self.settings.microsoft_configured and self.settings.mail_poll_minutes > 0:
            self._task = asyncio.create_task(self._loop(), name="mail-sync")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def run_once(self) -> None:
        with self.session_factory() as db:
            account_ids = list(
                db.execute(
                    select(OAuthMailAccount.id).join(User, User.id == OAuthMailAccount.user_id)
                ).scalars().all()
            )
        for account_id in account_ids:
            try:
                result = await sync_microsoft_account(self.session_factory, self.settings, account_id, self.extractor)
                if result.ledger_rows:
                    logger.info("Mail sync account %s imported %d ledger rows.", account_id, result.ledger_rows)
            except Exception as exc:
                logger.warning("Mail sync failed for account %s: %s", account_id, exc)

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Mail sync loop error: %s", exc)
            await asyncio.sleep(self.settings.mail_poll_minutes * 60)

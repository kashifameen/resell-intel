"""Order email import: Microsoft Graph polling + forwarding-webhook receipts -> per-user HMRC ledger."""

from __future__ import annotations

import asyncio
import difflib
import html as html_lib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from google.genai import types
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Deal, LedgerEntry, OAuthMailAccount, ProcessedEmail, User, UserDealState
from app.security import TokenCipher
from app.services import microsoft
from app.services.ai_budget import AIBudgetExceeded
from app.services.purchase_match import is_of
from app.services.research import extract_json_object

logger = logging.getLogger("resell-intel.orders")

TAG_RE = re.compile(r"<[^<>]+>")
WS_RE = re.compile(r"\s+")


@dataclass
class InboundEmail:
    internet_message_id: str
    subject: str
    sender: str
    body_text: str
    received_at: datetime | None = None


@dataclass
class ImportResult:
    processed: int = 0
    purchases: int = 0
    ledger_rows: int = 0
    matched_deals: int = 0
    skipped_duplicates: int = 0
    failed: int = 0  # could not be read this time
    unpaid: bool = False  # ... because the AI allowance is used up, which is not the e-mail's fault


# E-mails that could not be imported: {(user, message id): (first failure, tries, not again before)}. Reading one costs a little,
# so the tries get further apart; after TRY_FOR the sync stops asking for it and the user has been told for that long.
TRY_FOR = timedelta(days=3)
_failed: dict[tuple[int, str], tuple[datetime, int, datetime]] = {}


def _failed_again(key: tuple[int, str], now: datetime) -> bool:
    """Note one more failure. False once it has been tried for long enough."""
    first, tries, _ = _failed.get(key, (now, 0, now))
    if len(_failed) > 500:
        _failed.clear()
    _failed[key] = (first, tries + 1, now + min(timedelta(hours=24), timedelta(minutes=15) * 4 ** min(tries, 5)))
    return now - first < TRY_FOR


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
            self._client = genai.Client(api_key=self.settings.gemini_api_key)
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


def _match_deal(db: Session, user_id: int, title: str, sku: str, retailer: str) -> Deal | None:
    """Match an imported purchase to a recent deal visible to the user: SKU first, then fuzzy title (+retailer)."""
    since = datetime.now(timezone.utc) - timedelta(days=14)
    candidates = db.execute(
        select(Deal)
        .where(Deal.ingested_at >= since)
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

    with session_factory() as db:
        seen = db.execute(
            select(ProcessedEmail.id).where(
                ProcessedEmail.user_id == user_id, ProcessedEmail.internet_message_id == msg_id
            )
        ).scalar_one_or_none()
        if seen is not None:
            result.skipped_duplicates = 1
            return result

    try:
        data = await extractor.extract(email)
    except Exception as exc:
        logger.warning("Order extraction failed for user %s message %s: %s", user_id, msg_id[:40], exc)
        result.failed, result.unpaid = 1, isinstance(exc, AIBudgetExceeded)  # not marked processed: the next sync tries it again
        return result

    is_purchase = bool(data.get("is_retail_purchase"))
    items = [i for i in (data.get("items") or []) if isinstance(i, dict)] if is_purchase else []
    retailer = str(data.get("retailer") or "").strip()[:160]
    order_number = str(data.get("order_number") or "").strip()[:120]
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
        for idx, item in enumerate(items):
            title = str(item.get("title") or "").strip()[:300]
            if not title:
                continue
            try:
                qty = max(int(item.get("quantity") or 1), 1)
                unit_price = max(float(str(item.get("unit_price_gbp") or 0).replace("£", "").replace(",", "")), 0.0)
            except (TypeError, ValueError):
                qty, unit_price = 1, 0.0
            sku = str(item.get("sku") or "").strip()[:120]
            deal = _match_deal(db, user_id, title, sku, retailer)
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
    max_pages: int = 4,
) -> list[InboundEmail]:
    params = {
        "$filter": f"receivedDateTime ge {since.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "$select": "internetMessageId,subject,from,body,bodyPreview,receivedDateTime",
        "$orderby": "receivedDateTime desc",
        "$top": "50",
    }
    url: str | None = f"{settings.ms_graph_base_url.rstrip('/')}/me/messages"
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    messages: list[InboundEmail] = []
    try:
        pages = 0
        while url and pages < max_pages:
            resp = await client.get(
                url,
                params=params if pages == 0 else None,
                headers={"Authorization": f"Bearer {access_token}", "Prefer": 'outlook.body-content-type="text"'},
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Graph /me/messages HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            for m in data.get("value", []):
                body = m.get("body") or {}
                content = body.get("content") or m.get("bodyPreview") or ""
                if (body.get("contentType") or "").lower() == "html":
                    content = html_to_text(content)
                sender = ((m.get("from") or {}).get("emailAddress") or {})
                received = None
                if m.get("receivedDateTime"):
                    try:
                        received = datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00"))
                    except ValueError:
                        received = None
                messages.append(
                    InboundEmail(
                        internet_message_id=str(m.get("internetMessageId") or m.get("id") or ""),
                        subject=str(m.get("subject") or ""),
                        sender=f"{sender.get('name', '')} <{sender.get('address', '')}>",
                        body_text=content,
                        received_at=received,
                    )
                )
            url = data.get("@odata.nextLink")
            pages += 1
    finally:
        if owns:
            await client.aclose()
    return messages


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
        messages = await fetch_graph_messages(settings, token, since=since, http_client=http_client)
    except Exception as exc:
        with session_factory() as db:
            account = db.get(OAuthMailAccount, account_id)
            if account is not None:
                account.last_error = str(exc)[:500]
                db.commit()
        raise

    missed, read_until = [], now
    for email in messages:
        key = (user_id, (email.internet_message_id or "").strip())
        waits = key in _failed and now < _failed[key][2]
        r = ImportResult(failed=1)
        if not waits:
            try:
                r = await import_email(session_factory, user_id, email, extractor)
            except Exception:  # one e-mail must not keep the others out
                logger.exception("An order email of user %s could not be imported", user_id)
        if r.failed:
            if r.unpaid or (now - _failed[key][0] < TRY_FOR if waits else _failed_again(key, now)):
                read_until = min(read_until, email.received_at or now)  # so the next sync asks for it again
                missed.append(email.subject[:120])
                total.failed += 1
            continue
        _failed.pop(key, None)
        total.processed += r.processed
        total.purchases += r.purchases
        total.ledger_rows += r.ledger_rows
        total.matched_deals += r.matched_deals
        total.skipped_duplicates += r.skipped_duplicates

    with session_factory() as db:
        account = db.get(OAuthMailAccount, account_id)
        if account is not None:
            account.last_synced_at = read_until
            account.last_error = "" if not missed else (
                f"{len(missed)} email{'s' if len(missed) > 1 else ''} could not be read yet. The app keeps trying for 3 days; if an order is "
                f"still not in your ledger then, please log it by hand: {', '.join(missed[:5])}")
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

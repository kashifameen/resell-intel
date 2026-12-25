"""Order email import: Microsoft Graph polling + forwarding-webhook receipts -> per-user HMRC ledger."""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from google.genai import types
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Deal, LedgerEntry, OAuthMailAccount, ProcessedEmail, User, UserDealState
from app.security import TokenCipher
from app.services import auction_mail, mail_queue, microsoft, order_lines
from app.services.ai_budget import AIBudgetExceeded
from app.services.lego import is_lego_set, number_in
from app.services.purchase_match import is_of
from app.services.research import extract_json_object
from app.services.same_item import _other_colour
from app.services.stacking import shop_key

logger = logging.getLogger("resell-intel.orders")

READER_SEES = 14_000  # letters of an e-mail: an order of ten products at John Lewis, addresses and all
ANSWER_WITHIN = 60  # seconds for the AI: a connection that died without a word must not hold up the e-mails behind it
READ_WITHIN = 90  # ... and for the whole reading of one e-mail
SAME_ORDER_WITHIN = timedelta(days=180)  # a pre-order's receipt can come months after its confirmation; later the shop may use the number again
NEW_AT_ONCE = 200  # e-mails of a mailbox read in one go
MOST_PAGES = 400  # of 50 each: more than a mailbox takes in in two hours
BY_HAND = ("manual", "scan", "watchlist")  # purchases the user logged with a button
LOGGED_WITHIN = timedelta(days=3)  # ... this long before or after the shop's e-mail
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
    with_links: str = ""  # an eBay saved-search e-mail as it came, for services/auction_mail.py: ``body_text`` loses its links

    def __post_init__(self) -> None:
        self.internet_message_id, self.subject, self.sender, self.body_text = map(storable, (self.internet_message_id, self.subject, self.sender, self.body_text))
        self.body_text = order_lines.tidy(self.body_text)


@dataclass
class ImportResult:
    processed: int = 0
    purchases: int = 0
    ledger_rows: int = 0
    matched_deals: int = 0
    skipped_duplicates: int = 0
    failed: int = 0  # could not be read this time
    unpaid: bool = False  # ... because the AI allowance is used up, which is not the e-mail's fault
    auctions: int | None = None  # it was an eBay saved-search e-mail, with this many new auctions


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
    return order_lines.mail_text(_without_code(raw_html or ""))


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
and takeaways (Deliveroo, Just Eat, Uber Eats), groceries, travel/tickets, refunds, returns, cancelled orders, shipping/dispatch-only
notices, "ready to collect" and "delivered" notices, invitations and draws that were only entered, marketing newsletters, and
anything that is not a purchase confirmation. A pre-order that was placed is a purchase, also when it is paid later on dispatch.
The e-mail may have been forwarded: the shop is the original sender, not the person who forwarded it.

Read the items with care:
- One entry for each product line, every line of the order, none left out. Leave out delivery, gift wrap, vouchers and
  "you may also like" suggestions.
- "quantity" is the number of units bought of that line: from "Qty 2", "Quantity: 2", "x 2", "× 2" or "2 x". Do not take a pack size
  in the product's name ("36 booster packs", "Pack of 6", "10 x Intercessors") for it, and do not put the quantity in the title.
- "unit_price_gbp" is the price of ONE unit. Many shops print the price of the whole line: "Hobby Box × 2 £629.98" is quantity 2 at
  314.99 each. When a list price (RRP, "was") is printed too, it is the price really paid.
- "goods_total_gbp" is the subtotal of the goods as printed, "discount_gbp" the vouchers and promotions taken off the order,
  "delivery_gbp" the delivery charge, "order_total_gbp" the order's total. Gift cards, points and store credit are ways of paying,
  not a discount. Use 0 for what the e-mail does not say; never work one out yourself.
- When one e-mail holds several orders with a number each, give every item its own "order_number".
Return ONLY a raw JSON object:
{{"is_retail_purchase": true, "retailer": "Argos", "order_number": "ABC123", "cashback_gbp": 0.0,
  "goods_total_gbp": 399.99, "discount_gbp": 0.0, "delivery_gbp": 3.95, "order_total_gbp": 403.94,
  "items": [{{"title": "LEGO Star Wars 75367 Venator", "sku": "75367", "quantity": 1, "unit_price_gbp": 399.99}}]}}

From: {email.sender}
Subject: {email.subject}
Body:
{email.body_text[:READER_SEES]}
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


def _own_number(item: dict[str, Any], of_the_mail: str, mail: str) -> str:
    """An e-mail about several orders gives each item its number; one that is not in the e-mail is not believed."""
    own = storable(str(item.get("order_number") or "")).strip()[:120]
    return own.lstrip("#").strip() if own and order_lines.holds(mail, own) else of_the_mail


def _is_order_number(text: str) -> bool:
    """Not "N/A" or "Unknown", nor the one in the question's example."""
    return any(c.isdigit() for c in text) and text.strip(" #").upper() != "ABC123"


def _same_shop(one: str, other: str) -> bool:
    """"Amazon.co.uk" in the confirmation and "Amazon UK" in the next e-mail. A name that is missing says nothing against it."""
    of_both = {"shark": "sharkninja", "ninja": "sharkninja"}  # one shop, one row of order numbers
    return not one or not other or len({of_both.get(key, key) for key in (shop_key(one), shop_key(other))}) == 1


@dataclass
class _Held:
    """One line of an order as the ledger has it: a purchase that was sold in parts is one line again."""

    rows: list[LedgerEntry]
    left: int = 0

    def costs_the_same(self, line: order_lines.Line, printed: float) -> bool:
        first = self.rows[0]
        if first.source in BY_HAND or not line.unit or not first.actual_buy_gbp:  # a figure the user typed, or none
            return True
        paid = {first.actual_buy_gbp, first.printed_unit_gbp or first.actual_buy_gbp}
        read = {line.unit, printed} | ({line.unit / line.quantity, line.unit * line.quantity} if line.quantity > 1 else set())  # one of the two was read as the price of all
        return any(abs(one - other) < 0.02 for one in paid for other in read)


def _rows_of(db: Session, user_id: int, retailer: str, order_number: str, bought_at: datetime) -> list[LedgerEntry]:
    """The lines of an order. Its number may have been written with other dashes, or typed in by hand."""
    if not _is_order_number(order_number):
        return []
    number = order_lines.bare(order_number)
    kept = func.lower(LedgerEntry.order_number)
    for sign in ("-", " ", "#", "/", "."):
        kept = func.replace(kept, sign, "")
    rows = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user_id, LedgerEntry.order_number != "", kept == number).order_by(LedgerEntry.id))
    return [r for r in rows if (len(number) >= 8 or _same_shop(r.retailer, retailer)) and abs(_aware(r.bought_at) - bought_at) <= SAME_ORDER_WITHIN]  # no two shops share a number that long


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _copies(rows: list[LedgerEntry], items: list[tuple[order_lines.Line, float]]) -> dict[int, int]:
    """How many units of these (line, its price as printed) are in the ledger already, by their place in the e-mail: from another copy
    of the same e-mail (a mailbox that is read here and also forwards its orders sends each with a Message-ID of its own), from an
    earlier one about the same order, or typed in by hand with its order number."""
    lines: dict[int, _Held] = {}
    for r in rows:
        held = lines.setdefault(r.split_from_id or r.id, _Held([]))
        held.rows.append(r)
        held.left += r.quantity_bought
    found: dict[int, int] = {}
    same_names = (lambda a, b: " ".join(a.lower().split()) == " ".join(b.lower().split()), _same_line)  # the very same names first
    for as_many in (True, False):
        for same_name in same_names:
            for item, printed in items:
                for held in lines.values():
                    need = item.quantity - found.get(item.at, 0)
                    if need <= 0:
                        break
                    if held.left and (held.left == need or not as_many) and same_name(held.rows[0].title, item.title) and held.costs_the_same(item, printed):
                        took = min(need, held.left)
                        held.left -= took
                        found[item.at] = found.get(item.at, 0) + took
                        for r in held.rows:
                            if not r.actual_buy_gbp and item.unit and r.source not in BY_HAND and not r.is_sold:  # the first e-mail did not say what it cost
                                r.actual_buy_gbp, r.printed_unit_gbp = round(item.unit, 2), printed if printed != item.unit else None
    return found


def _logged_by_hand(db: Session, user_id: int, retailer: str, bought_at: datetime, line: order_lines.Line, printed: float, deal: Deal | None) -> list[LedgerEntry]:
    """The purchase the user logged with a button before this e-mail was read, and what was sold of it since: the same product at about
    this price (with delivery and vouchers, or without), at the same shop, within three days, and claimed by no other e-mail. One with
    as many units goes first. A white controller is not the black one of this e-mail."""
    groups: dict[int, list[LedgerEntry]] = {}
    for row in db.scalars(select(LedgerEntry).where(
            LedgerEntry.user_id == user_id, LedgerEntry.source.in_(BY_HAND), LedgerEntry.order_number == "", LedgerEntry.internet_message_id.is_(None),
            LedgerEntry.bought_at >= bought_at - LOGGED_WITHIN, LedgerEntry.bought_at <= bought_at + LOGGED_WITHIN).order_by(LedgerEntry.id)):
        groups.setdefault(row.split_from_id or row.id, []).append(row)
    found = []
    for rows in groups.values():
        row = rows[0]
        about = not line.unit or any(abs(row.actual_buy_gbp - price) <= price * 0.15 for price in (line.unit, printed))
        if about and _same_shop(row.retailer, retailer) and not _other_colour(row.title.lower(), line.title.lower()) \
                and ((deal is not None and row.deal_id == deal.id) or _same_line(row.title, line.title) or is_of(line.title, row, line.sku)):
            found.append(rows)
    return min(found, key=lambda rows: sum(r.quantity_bought for r in rows) != line.quantity) if found else []


def already_read(session_factory: sessionmaker[Session], user_id: int, message_id: str) -> bool:
    with session_factory() as db:
        return db.scalar(select(ProcessedEmail.id).where(ProcessedEmail.user_id == user_id, ProcessedEmail.internet_message_id == message_id)) is not None


def _bought_at(email: InboundEmail) -> datetime:
    """The day the shop wrote: of a forwarded e-mail that is in the text."""
    came = _aware(email.received_at or datetime.now(timezone.utc))
    wrote = order_lines.forwarded_date(email.body_text)
    return datetime(wrote.year, wrote.month, wrote.day, 12, tzinfo=timezone.utc) if wrote and timedelta(0) < came.date() - wrote <= timedelta(days=730) else came


def emailed_before(db: Session, user_id: int, deal: Deal, quantity: int, price: float, now: datetime | None = None) -> LedgerEntry | None:
    """The purchase of this deal that the shop's e-mail put in the ledger before the user pressed "Bought". An e-mail's line has no
    selling plan; once the button gave it one it is taken, so a second press is a second purchase."""
    now = now or datetime.now(timezone.utc)
    for row in db.scalars(select(LedgerEntry).where(
            LedgerEntry.user_id == user_id, LedgerEntry.source.not_in(BY_HAND), LedgerEntry.target_exit_platform == "", LedgerEntry.bought_at >= now - LOGGED_WITHIN,
            LedgerEntry.quantity_bought == quantity).order_by(LedgerEntry.id)):
        about = any(abs(price - paid) <= paid * 0.15 for paid in (row.actual_buy_gbp, row.printed_unit_gbp or 0) if paid)
        if about and not row.is_sold and not _other_colour(row.title.lower(), deal.title.lower()) and (row.deal_id == deal.id or is_of(row.title, deal, row.sku)):
            return row
    return None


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

    is_purchase = str(data.get("is_retail_purchase")).strip().lower() in ("true", "1", "1.0", "yes")
    items = [i for i in (data.get("items") or []) if isinstance(i, dict)] if is_purchase else []
    retailer = storable(str(data.get("retailer") or "")).strip()[:160]
    mail = f"{' '.join(email.subject.split())[:300]}\n{email.body_text}"
    order_number = order_lines.order_number(storable(str(data.get("order_number") or "")), mail)
    cashback_total = order_lines.money(data.get("cashback_gbp"))
    read = [order_lines.Line(title=storable(str(item.get("title") or "")).strip()[:300], quantity=order_lines.units(item.get("quantity")), unit=order_lines.money(item.get("unit_price_gbp")),
                             sku=storable(str(item.get("sku") or "")).strip()[:120], order_number=_own_number(item, order_number, mail), at=at) for at, item in enumerate(items)]
    read = order_lines.beside(mail, [line for line in read if line.title])
    goods, delivery, total = (order_lines.money(data.get(f"{k}_gbp")) for k in ("goods_total", "delivery", "order_total"))
    subtotals = order_lines.subtotals_in(mail)
    if subtotals and goods and abs(goods - sum(subtotals)) >= 0.01 and not order_lines.prints(mail, goods):
        goods = 0.0  # worked out from the prices it read, so it proves nothing: £75.00 for three at the list price
    totals = order_lines.Totals(goods, subtotals, order_lines.off(data.get("discount_gbp")), delivery, total, mail)
    read = order_lines.settle(read, totals)
    printed = {line.at: line.unit for line in read}  # without vouchers and delivery: so the next e-mail about this order may print it
    read = order_lines.paid(read, totals)
    look = order_lines.does_not_add_up(read, totals)

    with session_factory() as db:
        try:
            db.add(
                ProcessedEmail(
                    user_id=user_id,
                    internet_message_id=msg_id,
                    is_purchase=bool(read),
                    subject=email.subject[:300],
                )
            )
            db.flush()
        except IntegrityError:
            db.rollback()
            result.skipped_duplicates = 1
            return result

        result.processed = 1
        if read:
            result.purchases = 1
        bought_at = _bought_at(email)
        copies: dict[int, int] = {}
        in_the_ledger: list[LedgerEntry] = []
        for number in dict.fromkeys(line.order_number for line in read):
            rows = _rows_of(db, user_id, retailer, number, bought_at)
            copies |= _copies(rows, [(line, printed[line.at]) for line in read if line.order_number == number])
            in_the_ledger += rows
        # What this order has earned back already is not earned again: a second e-mail says it once more
        cashback_left = max(0.0, round(cashback_total - sum(r.cashback_earned_gbp or 0.0 for r in in_the_ledger), 2))
        for line in read:
            idx, title, sku, unit_price = line.at, line.title, line.sku, line.unit
            qty = line.quantity - copies.get(idx, 0)  # an order that grew, or was first read as less: only what is new
            if qty <= 0:
                result.skipped_duplicates = 1
                continue
            deal = _match_deal(db, user_id, title, sku, retailer, bought_at)
            by_hand = _logged_by_hand(db, user_id, retailer, bought_at, line, printed[idx], deal) if idx not in copies else []
            logged, plans = sum(r.quantity_bought for r in by_hand), {}
            for row in sorted(by_hand, key=lambda r: not r.is_sold):  # they get their order number and keep every figure the user gave
                if row.quantity_bought <= qty or row.is_sold and qty:
                    row.order_number, row.internet_message_id = line.order_number, f"{msg_id[:480]}#{idx}#{row.id}"
                    qty -= min(qty, row.quantity_bought)
                    if not row.is_sold and not row.cashback_earned_gbp:
                        row.cashback_earned_gbp, cashback_left = cashback_left, 0.0
                    elif row.cashback_earned_gbp:
                        cashback_left = max(0.0, round(cashback_left - row.cashback_earned_gbp, 2))
                elif qty and logged > qty:
                    # Three were logged at once and bought in three orders: each e-mail takes its own out of that line, so it stays three
                    share = round(row.cashback_earned_gbp * qty / row.quantity_bought, 2)
                    row.quantity_bought -= qty
                    row.cashback_earned_gbp = round(row.cashback_earned_gbp - share, 2)
                    cashback_left = max(cashback_left, share)
                    plans = {name: getattr(row, name) for name in ("target_exit_platform", "target_sell_gbp", "target_roi_pct")}
                    deal = deal or (db.get(Deal, row.deal_id) if row.deal_id else None)
            if not qty:
                result.skipped_duplicates = 1
                continue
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
                    cashback_earned_gbp=cashback_left,
                    order_number=line.order_number,
                    printed_unit_gbp=printed[idx] if printed[idx] != unit_price else None,
                    bought_at=bought_at,
                    source=source,
                    # internetMessageId is unique per user; suffix for multi-item orders
                    internet_message_id=msg_id if idx == 0 else f"{msg_id}#{idx}",
                    **plans,
                )
            )
            cashback_left = 0.0
            result.ledger_rows += 1
        if cashback_left and not result.ledger_rows and (held := next((r for r in in_the_ledger if not r.is_sold), None)):  # a later e-mail tells it
            held.cashback_earned_gbp = round((held.cashback_earned_gbp or 0.0) + cashback_left, 2)
        if look and result.ledger_rows:  # a copy of an order that is held already changes nothing
            mail_queue.ask_for_a_look(db, user_id, email, f"{order_number or email.subject[:120] or retailer}: {look}")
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
                sender = ((m.get("from") or {}).get("emailAddress") or {})
                sender = f"{sender.get('name', '')} <{sender.get('address', '')}>"
                as_it_came = storable(content) if auction_mail.is_alert(sender, str(m.get("subject") or ""), content) else ""
                if (body.get("contentType") or "").lower() == "html":
                    content = html_to_text(content)
                messages.append(
                    InboundEmail(
                        internet_message_id=message_id,
                        subject=str(m.get("subject") or ""),
                        sender=sender,
                        body_text=order_lines.tidy(content)[:mail_queue.LONGEST],
                        received_at=received,
                        with_links=as_it_came,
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
            if email.with_links and (new := auction_mail.take(session_factory, user_id, sender=email.sender, subject=email.subject, body=email.with_links,
                                                              message_id=email.internet_message_id.strip(), received=email.received_at)) is not None:
                r = ImportResult(processed=1, auctions=new)
            else:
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

"""Products a user does not want to hear about for a while: no alert, and their cards count as dismissed for that user.

Nothing else changes: the deal is still priced and still on everyone else's feed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deal, MutedProduct
from app.services.monitor_embed import _TITLE_RE
from app.services.product_key import plain_title, product_key
from app.services.user_state import get_state, visible_to

DAYS = 30
LOOK_BACK_DAYS = 30


def key_of(title: str, url: str = "") -> str:
    """The product's own key, or its plain title when the title does not pin one product down."""
    return product_key(title or "", url or "") or f"title:{' '.join(plain_title(title or '').lower().split())}"[:120]


def keys_of(title: str, url: str = "", post: str = "") -> set[str]:
    """The names a mute of this product may stand under: its own, and the post's own title where only a field below it said the size, the
    storage or the console (muted before the update that reads them, the product still stands under that one). What the title itself says
    is another product: the vinyl of a muted CD, the Digital Edition. ``post``: the deal's raw text."""
    found = _TITLE_RE.search(post or "")
    own = found[1].strip() if found else ""
    return {key_of(title, url), key_of(own if own and (title or "").startswith(own) else title, url)}


def rename_keys(db: Session) -> int:
    """After a change of ``product_key``: every mute under the name its product has now, or the alerts are back while Settings still lists
    it. Of two for one product the one that lasts longer stays. A LEGO set's number may stand in its link only, and never changes."""
    renamed, kept = [], set()
    for row in db.execute(select(MutedProduct).order_by(MutedProduct.until.desc(), MutedProduct.id.desc())).scalars().all():
        new = row.product_key if row.product_key.startswith("lego:") or not row.title else key_of(row.title)
        if (row.user_id, new) in kept:
            db.delete(row)
            continue
        kept.add((row.user_id, new))
        if new != row.product_key:
            row.product_key = f"renamed:{row.id}"  # one name may be on its way to another row: no two may have it at any moment
            renamed.append((row, new))
    db.flush()
    for row, new in renamed:
        row.product_key = new
    db.flush()
    return len(renamed)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def mute(db: Session, user_id: int, deal: Deal, now: datetime | None = None) -> tuple[MutedProduct, list[str]]:
    """(the mute, the deals it took off this user's feed)."""
    now = now or _now()
    key = key_of(deal.title, deal.buy_url)
    row = db.execute(select(MutedProduct).where(MutedProduct.user_id == user_id, MutedProduct.product_key == key)).scalar_one_or_none()
    if row is None:
        row = MutedProduct(user_id=user_id, product_key=key, title=(deal.title or "")[:300])
        db.add(row)
    elif (row.until if row.until.tzinfo else row.until.replace(tzinfo=timezone.utc)) <= now:
        row.created_at = now  # that one had ended: this is a new mute, not weeks of the old one
    row.until = now + timedelta(days=DAYS)
    gone = []
    recent = db.execute(select(Deal.id, Deal.title, Deal.buy_url, Deal.raw_text).where(
        visible_to(user_id), Deal.qualified.is_(True), Deal.ingested_at >= now - timedelta(days=LOOK_BACK_DAYS))).all()
    for deal_id, *names in [(deal.id, deal.title, deal.buy_url), *recent]:
        if deal_id not in gone and (deal_id == deal.id or key in keys_of(*names)):
            state = get_state(db, user_id, deal_id, create=True)
            if state.status in ("new", "passed"):  # one that is watched or bought stays where the user put it
                state.status = "passed"
                gone.append(deal_id)
    db.flush()
    return row, gone


def unmute(db: Session, user_id: int, mute_id: int) -> bool:
    """Alerts come back, and so do the cards it took off (those under "Dismissed" of the same product)."""
    row = db.get(MutedProduct, mute_id)
    if row is None or row.user_id != user_id:
        return False
    since = _now() - timedelta(days=LOOK_BACK_DAYS)
    for deal_id, title, url in db.execute(select(Deal.id, Deal.title, Deal.buy_url).where(visible_to(user_id), Deal.ingested_at >= since)).all():
        state = get_state(db, user_id, deal_id)
        if state is not None and state.status == "passed" and row.product_key in keys_of(title, url, db.scalar(select(Deal.raw_text).where(Deal.id == deal_id))):
            state.status = "new"
    db.delete(row)
    return True


def current(db: Session, user_id: int, now: datetime | None = None) -> list[MutedProduct]:
    return list(db.execute(select(MutedProduct).where(MutedProduct.user_id == user_id, MutedProduct.until > (now or _now())).order_by(MutedProduct.id.desc())).scalars())


def is_muted(db: Session, user_id: int, title: str, url: str = "", now: datetime | None = None) -> bool:
    rows = current(db, user_id, now)
    return bool(rows) and not {row.product_key for row in rows}.isdisjoint(keys_of(title, url))


def users_who_muted(db: Session, deal: Deal, now: datetime | None = None) -> set[int]:
    """Who does not want this new deal; it is put under "Dismissed" for them."""
    rows = db.execute(select(MutedProduct.user_id, MutedProduct.product_key).where(MutedProduct.until > (now or _now()))).all()
    if not rows or deal.owner_user_id is not None:  # someone's own scan: they asked for it
        return set()
    keys = keys_of(deal.title, deal.buy_url, deal.raw_text)
    users = {user_id for user_id, muted in rows if muted in keys}
    for user_id in users:
        state = get_state(db, user_id, deal.id, create=True)
        if state.status == "new":
            state.status = "passed"
    return users

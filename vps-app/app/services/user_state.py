"""Per-user views over the shared deal feed (visibility, workflow status, ledger rollups)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Deal, LedgerEntry, User, UserDealState


def visible_to(user_id: int):
    """SQL clause: shared Discord feed deals plus the user's own private (scanned) deals."""
    return or_(Deal.owner_user_id.is_(None), Deal.owner_user_id == user_id)


def not_dismissed(user_id: int):
    """SQL clause: without the deals this user dismissed. They stay under "Dismissed"."""
    return Deal.id.notin_(select(UserDealState.deal_id).where(UserDealState.user_id == user_id, UserDealState.status == "passed"))


def get_visible_deal(db: Session, user: User, deal_id: str) -> Deal:
    deal = db.execute(
        select(Deal).options(selectinload(Deal.comps)).where(Deal.id == deal_id, visible_to(user.id))
    ).scalar_one_or_none()
    if deal is None:
        raise HTTPException(status_code=404, detail="Deal not found.")
    return deal


def get_state(db: Session, user_id: int, deal_id: str, *, create: bool = False) -> UserDealState | None:
    state = db.execute(
        select(UserDealState).where(UserDealState.user_id == user_id, UserDealState.deal_id == deal_id)
    ).scalar_one_or_none()
    if state is None and create:
        state = UserDealState(user_id=user_id, deal_id=deal_id, status="new")
        db.add(state)
        db.flush()
    return state


def attach_user_state(db: Session, user: User, deals: list[Deal]) -> None:
    """Annotate deals (non-persistent attrs) with the user's status, cashback %, and ledger rows."""
    ids = [d.id for d in deals]
    states: dict[str, UserDealState] = {}
    ledger: dict[str, list[LedgerEntry]] = {}
    if ids:
        for st in db.execute(
            select(UserDealState).where(UserDealState.user_id == user.id, UserDealState.deal_id.in_(ids))
        ).scalars():
            states[st.deal_id] = st
        for le in db.execute(
            select(LedgerEntry).where(LedgerEntry.user_id == user.id, LedgerEntry.deal_id.in_(ids)).order_by(LedgerEntry.id.asc())
        ).scalars():
            ledger.setdefault(le.deal_id, []).append(le)
    for d in deals:
        st = states.get(d.id)
        entries = ledger.get(d.id, [])
        d.user_status = st.status if st else "new"
        d.user_cashback_pct = st.cashback_pct if st else None
        d.user_ledger = entries
        d.user_sold = any(e.is_sold for e in entries)
        realized = [e.realized_profit_gbp for e in entries if e.is_sold and e.realized_profit_gbp is not None]
        d.user_realized = round(sum(realized), 2) if realized else None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)

"""Past alerts (/alerts/sent): every alert the user was sent, newest first, with its links and what the app found out about it since.
A tap on a watchlist alert opens it here (?show=<its number>), at the top of the page."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.auth import get_current_user, login_redirect
from app.models import SentAlert
from app.services import sent_alerts
from app.services.link_checker import DEAD_STATUSES
from app.services.long_holds import number_of

router = APIRouter(tags=["alerts"])


def _number(text: str) -> int:
    return int(text) if text.isascii() and text.isdigit() and len(text) < 16 else 0


@router.get("/alerts/sent", response_class=HTMLResponse)
def sent_alerts_page(request: Request, show: str = "", shelf: str = "", q: str = "", before: str = ""):
    """Not "async": finding the checks reads every deal of those days, and nothing else may wait for that."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    shelf, words = shelf if shelf in sent_alerts.SHELVES else "", " ".join(q.split())[:200]
    with request.app.state.session_factory() as db:
        alerts, older = sent_alerts.listed(db, user.id, shelf=shelf, words=words, before=_number(before))
        shown = db.execute(select(SentAlert).where(SentAlert.id == _number(show), SentAlert.user_id == user.id)).scalar_one_or_none() if show else None
        checks = sent_alerts.checks(db, user.id, alerts + ([shown] if shown is not None and shown not in alerts else []))
        shelves = sent_alerts.shelves(db, user.id)
        sets = request.app.state.retiring_lego.known()
        holds = {a.id: number for a in [*alerts, shown] if a is not None and a.shelf == "retiring" and not any("/holds/" in url for _, url in a.links)
                 and (number := number_of(a.product_title, a.product_url)) in sets}  # those from before each set had its report
        return request.app.state.templates.TemplateResponse(
            request=request, name="sent_alerts.html",
            context={"alerts": [a for a in alerts if a is not shown], "shown": shown, "show_gone": bool(show) and shown is None, "older": alerts[-1].id if older else 0,
                     "checks": checks, "holds": holds, "dead": DEAD_STATUSES, "shelves": shelves, "shelf_names": sent_alerts.SHELVES, "shelf": shelf, "words": words, "later": bool(_number(before)),
                     "keep_days": sent_alerts.KEEP_DAYS, "home": request.app.state.settings.normalized_base_url + "/", "current_user": user, "active_nav": "inbox"},
        )

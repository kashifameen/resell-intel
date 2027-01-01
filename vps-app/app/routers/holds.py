"""Long-term holds (/holds): the LEGO sets worth keeping for years, and one report for each (/holds/77037) that says why."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from app.auth import get_current_user, login_redirect
from app.models import Deal
from app.services import long_holds
from app.services.long_holds import FAIR, GOOD, NO, SLOW, UNKNOWN
from app.services.user_state import visible_to
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["holds"])
GROUPS = {"buy": GOOD, "fair": FAIR, "check": UNKNOWN, "slow": SLOW, "dear": NO, "waiting": ""}


@router.get("/holds", response_class=HTMLResponse)
def holds_page(request: Request):
    """Not "async": it reads the LEGO deals of two weeks, and nothing else may wait for that."""
    if not getattr(request.app.state.settings, "long_term_holds_enabled", False):
        return RedirectResponse(url="/", status_code=302)
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    state = request.app.state
    state.long_holds.ready(user.id)
    with state.session_factory() as db:
        holds = state.long_holds.listed(db, user.id, get_or_create_runtime_settings(db, state.settings, user.id))
        return state.templates.TemplateResponse(request=request, name="holds.html", context={
            "groups": {name: [h for h in holds if h.level == level] for name, level in GROUPS.items()}, "total": len(holds), "on": state.settings.retiring_lego_enabled,
            "study": long_holds, "current_user": user, "active_nav": "holds"})


@router.get("/holds/{number}", response_class=HTMLResponse)
def hold_report_page(number: str, request: Request, deal: str = ""):
    """``?deal=``: at the price of this deal where that still stands, for a link from its own report."""
    if not getattr(request.app.state.settings, "long_term_holds_enabled", False):
        return RedirectResponse(url="/", status_code=302)
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    state = request.app.state
    if number in state.retiring_lego.known():
        state.long_holds.ready(user.id)
    with state.session_factory() as db:
        row = db.execute(select(Deal).where(Deal.id == deal, visible_to(user.id))).scalar_one_or_none() if deal else None
        hold = state.long_holds.report(db, user.id, get_or_create_runtime_settings(db, state.settings, user.id), number, row)
        return state.templates.TemplateResponse(request=request, name="hold_report.html" if hold else "hold_none.html", status_code=200 if hold else 404,
                                                context={"h": hold, "study": long_holds, "current_user": user, "active_nav": "holds"})

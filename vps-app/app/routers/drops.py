"""Limited Drops (/drops): every limited record, book, game and collectible the app found, in one list, whether or not a phone was told about it.
An alert opens it here (?show=i12), at the top of the page, also when it has sold out since."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import get_current_user, login_redirect
from app.services import drop_board
from app.services.scarcity import artist_list, on_list
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["drops"])


@router.get("/drops", response_class=HTMLResponse)
def drops_page(request: Request, kind: str = "", show: str = "", page: str = "", listed: str = ""):
    """Open to everybody, like the raffles: nothing on it is a user's own but the A-List marks and what their phone was told."""
    state, user, now = request.app.state, get_current_user(request), datetime.now(timezone.utc)
    kind = kind if kind in drop_board.KINDS or kind == drop_board.GONE else ""
    number = int(page) if page.isascii() and page.isdigit() and 0 < len(page) < 5 and int(page) else 1
    calendar = getattr(state, "drop_calendar", None)
    with state.session_factory() as db:
        artists = artist_list(get_or_create_runtime_settings(db, state.settings, user.id).vinyl_artists) if user is not None else []
        user_id = user.id if user is not None else 0
        here, past = drop_board.everything(db, user_id, artists, now, calendar_on=calendar.is_on if calendar is not None else None)
        mine = drop_board.named(db, show, user_id, artists, now) if show else []
    shown_ids = {c.id for c in mine}
    past = [c for c in past if c.id not in shown_ids]
    cards = past if kind == drop_board.GONE else [c for c in drop_board.of_kind(here, kind, now) if not {c.id, *c.also} & shown_ids]
    start = (number - 1) * drop_board.A_PAGE
    return state.templates.TemplateResponse(
        request=request, name="drops.html",
        context={"mine": mine, "show_gone": bool(show) and not mine, "cards": cards[start:start + drop_board.A_PAGE], "all_here": len(here),
                 "kinds": [(key, name, len(drop_board.of_kind(here, key, now))) for key, name in drop_board.KINDS.items()], "kind": kind,
                 "gone": past[:drop_board.A_FEW] if number == 1 and not kind else [], "all_gone": len(past), "gone_days": drop_board.GONE_DAYS,
                 "number": number, "later": len(cards) > start + drop_board.A_PAGE, "artists": artists, "just_listed": on_list(artists, listed) if listed else "",
                 "current_user": user, "is_guest": user is None, "active_nav": "drops"},
    )


@router.post("/drops/a-list")
def add_to_a_list(request: Request, artist: str = Form(default=""), back: str = Form(default="")):
    """One tap on a card: this artist's records are told from now on, also when anybody can order one."""
    kind = back if back in drop_board.KINDS else ""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, back="/drops" + (f"?kind={kind}" if kind else ""))
    name = " ".join(artist.replace(",", " ").replace(";", " ").split())[:80]
    state = request.app.state
    with state.session_factory() as db:
        row = get_or_create_runtime_settings(db, state.settings, user.id)
        names = artist_list(row.vinyl_artists)
        if name and not on_list(names, name):
            row.vinyl_artists = "\n".join(artist_list("\n".join([*names, name])))
            db.commit()
    return RedirectResponse("/drops?" + urlencode({k: v for k, v in (("kind", kind), ("listed", name)) if v}), status_code=303)

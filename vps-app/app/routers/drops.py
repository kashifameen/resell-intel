"""Vinyl & Drops (/drops): every limited record, book, game and collectible the app found, whether or not a phone was told about it.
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
def drops_page(request: Request, lane: str = "", kind: str = "", show: str = "", page: str = "", listed: str = ""):
    """Open to everybody, like the raffles: nothing on it is a user's own but the A-List marks."""
    state, user, now = request.app.state, get_current_user(request), datetime.now(timezone.utc)
    lane = lane if lane in drop_board.PILLS else ""
    kind = kind if lane == drop_board.VINYL and kind in drop_board.KINDS else ""
    number = int(page) if page.isascii() and page.isdigit() and 0 < len(page) < 5 else 1
    calendar = getattr(state, "drop_calendar", None)
    with state.session_factory() as db:
        artists = artist_list(get_or_create_runtime_settings(db, state.settings, user.id).vinyl_artists) if user is not None else []
        user_id = user.id if user is not None else 0
        here, past = drop_board.everything(db, user_id, artists, now, calendar_on=calendar.is_on if calendar is not None else None)
        mine = drop_board.named(db, show, user_id, artists, now) if show else []
    counts = {pill: len(drop_board.of_pill(here, pill, now)) for pill in drop_board.PILLS}
    of_lane = drop_board.of_pill(here, lane, now)
    kinds = {k: len(drop_board.of_kind(of_lane, k)) for k in drop_board.KINDS} if lane == drop_board.VINYL else {}
    shown_ids = {c.id for c in mine}
    cards = [c for c in drop_board.of_kind(of_lane, kind) if c.id not in shown_ids]
    start = (number - 1) * drop_board.A_PAGE
    gone = [c for c in drop_board.of_kind(drop_board.of_pill(past, lane, now), kind) if c.id not in shown_ids] if lane != drop_board.RADAR else []
    here_url = "/drops?" + urlencode({k: v for k, v in (("lane", lane), ("kind", kind)) if v})
    return state.templates.TemplateResponse(
        request=request, name="drops.html",
        context={"mine": mine, "show_gone": bool(show) and not mine, "cards": cards[start:start + drop_board.A_PAGE], "gone": gone[:drop_board.A_PAGE] if number == 1 else [],
                 "all_here": len(here), "counts": counts, "kinds": kinds, "lane": lane, "kind": kind, "pills": drop_board.PILLS, "kind_names": drop_board.KINDS,
                 "number": number, "later": len(cards) > start + drop_board.A_PAGE, "here_url": here_url, "artists": artists, "just_listed": on_list(artists, listed) if listed else "",
                 "gone_days": drop_board.GONE_DAYS, "current_user": user, "is_guest": user is None, "active_nav": "drops"},
    )


@router.post("/drops/a-list")
def add_to_a_list(request: Request, artist: str = Form(default=""), back: str = Form(default="")):
    """One tap on a card: this artist's records are told from now on, also when anybody can order one."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    name = " ".join(artist.replace(",", " ").replace(";", " ").split())[:80]
    state = request.app.state
    with state.session_factory() as db:
        row = get_or_create_runtime_settings(db, state.settings, user.id)
        names = artist_list(row.vinyl_artists)
        if name and not on_list(names, name):
            row.vinyl_artists = "\n".join(artist_list("\n".join([*names, name])))
            db.commit()
    lane = back if back in drop_board.PILLS else ""
    return RedirectResponse("/drops?" + urlencode({k: v for k, v in (("lane", lane), ("listed", name)) if v}), status_code=303)

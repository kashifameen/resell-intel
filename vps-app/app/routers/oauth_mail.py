"""Order email sync: Microsoft Outlook/Hotmail/Live OAuth2 connect, manual sync, and per-user forwarding webhook."""

from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth import get_current_user, login_redirect
from app.models import OAuthMailAccount, User
from app.routers.auth_routes import start_microsoft_flow
from app.services import microsoft
from app.services.inbound_mail import ForwardingVerification, take_in
from app.services.order_importer import html_to_text, sync_microsoft_account

logger = logging.getLogger("resell-intel.mail")

router = APIRouter(tags=["mail"])


class InboundEmailPayload(BaseModel):
    """Generic email-routing webhook body (e.g. Cloudflare Email Worker / Mailgun route reformatted to JSON)."""

    message_id: str = Field(default="", alias="message_id")
    from_: str = Field(default="", alias="from")
    to: str = ""
    subject: str = ""
    text: str = ""
    html: str = ""

    model_config = {"populate_by_name": True}


@router.get("/mail/microsoft/connect")
async def connect_microsoft_mail(request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not request.app.state.settings.microsoft_configured:
        return RedirectResponse(url="/settings?mail=not_configured#mail", status_code=303)
    return start_microsoft_flow(request, mode="mail", scopes=microsoft.MAIL_SCOPES, user_id=user.id, next_url="/settings")


@router.post("/mail/microsoft/disconnect")
async def disconnect_microsoft_mail(request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        account = db.execute(
            select(OAuthMailAccount).where(OAuthMailAccount.user_id == user.id, OAuthMailAccount.provider == "microsoft")
        ).scalar_one_or_none()
        if account is not None:
            db.delete(account)
            db.commit()
    return RedirectResponse(url="/settings?mail=disconnected#mail", status_code=303)


@router.post("/mail/sync", response_class=HTMLResponse)
async def sync_orders_now(request: Request):
    """'Sync Orders Now' (HTMX): pull new Outlook messages and import retail purchases into the user's ledger."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        account = db.execute(
            select(OAuthMailAccount).where(OAuthMailAccount.user_id == user.id, OAuthMailAccount.provider == "microsoft")
        ).scalar_one_or_none()
    if account is None:
        return HTMLResponse('<span class="text-amber-300">Connect a Microsoft mailbox first.</span>')
    try:
        result = await sync_microsoft_account(
            request.app.state.session_factory,
            request.app.state.settings,
            account.id,
            request.app.state.order_extractor,
            http_client=getattr(request.app.state, "oauth_http_client", None),
        )
    except Exception as exc:
        logger.warning("Manual mail sync failed for user %s: %s", user.id, exc)
        return HTMLResponse(f'<span class="text-rose-300">Sync failed: {str(exc)[:160]}</span>', status_code=200)
    return HTMLResponse(
        f'<span class="text-emerald-300">Synced: {result.processed} new emails checked, '
        f"{result.ledger_rows} purchase(s) added to your ledger ({result.matched_deals} matched to deals).</span>"
        + (f' <span class="text-amber-300">{result.failed} could not be read yet and will be tried again.</span>' if result.failed else "")
    )


@router.post("/api/inbound-email/{forwarding_token}", status_code=status.HTTP_202_ACCEPTED)
async def inbound_forwarded_email(
    forwarding_token: str,
    payload: InboundEmailPayload,
    request: Request,
    x_webhook_secret: str | None = Header(default=None, alias="X-Webhook-Secret"),
) -> dict:
    """Receipts forwarded to <forwarding_token>@orders.kashjelly.vip (Gmail/iCloud) arrive here via email routing."""
    settings = request.app.state.settings
    expected = settings.inbound_email_secret
    if not expected or not x_webhook_secret or not hmac.compare_digest(x_webhook_secret.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing X-Webhook-Secret.")

    with request.app.state.session_factory() as db:
        user = db.execute(select(User).where(User.forwarding_token == forwarding_token.strip().lower())).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Unknown forwarding address.")

    body = payload.text or html_to_text(payload.html)
    kept = take_in(request.app.state.session_factory, user.id, sender=payload.from_, subject=payload.subject, body=body, message_id=payload.message_id, page=payload.html)
    if isinstance(kept, ForwardingVerification):
        return {"status": "forwarding_verification"}
    if kept is None:  # no room, so the relay should send it again
        raise HTTPException(status_code=503, detail="Too many emails are waiting to be read. Please send it again later.", headers={"Retry-After": "900"})
    result = await request.app.state.mail_queue.read(kept, first=True) if isinstance(kept, int) else kept
    if result is None or result.failed:
        return {"status": "waiting"}  # kept here, and tried again
    if result.skipped_duplicates:
        return {"status": "duplicate"}
    if result.auctions is not None:
        return {"status": "auctions", "new": result.auctions}
    return {"status": "processed", "purchases": result.purchases, "ledger_rows": result.ledger_rows, "matched_deals": result.matched_deals}

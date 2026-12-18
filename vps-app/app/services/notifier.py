"""Dual instant push notification dispatcher: Native Firebase FCM (non-collapsible) + Free VPS ntfy (+ optional Telegram)."""

from __future__ import annotations

import asyncio
import html
import logging
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import AppSettings, Deal, DeviceToken, User
from app.services.payouts import best_exit_summary

logger = logging.getLogger("resell-intel.notifier")

_firebase_app: Any = None


def _ensure_firebase_app(service_account_path: str) -> Any | None:
    """Lazily initialize firebase_admin from the service account JSON file."""
    global _firebase_app
    if _firebase_app is not None:
        return _firebase_app

    path = Path(service_account_path)
    if not service_account_path or not path.is_file():
        return None

    try:
        import firebase_admin
        from firebase_admin import credentials

        if firebase_admin._apps:
            _firebase_app = firebase_admin.get_app()
        else:
            cred = credentials.Certificate(str(path))
            _firebase_app = firebase_admin.initialize_app(cred)
        logger.info("Initialized Firebase Admin SDK from %s", path.name)
        return _firebase_app
    except Exception as exc:
        logger.error("Failed to initialize Firebase Admin SDK: %s", exc)
        return None


async def send_deal_notifications(
    deal: Deal,
    settings: Settings,
    *,
    session_factory: sessionmaker[Session] | None = None,
    http_client: httpx.AsyncClient | None = None,
    alert_reason: str = "High ROI Flip",
    user: User | None = None,
    user_settings: AppSettings | None = None,
) -> dict[str, bool]:
    """Send high-priority FCM (non-collapsible), free VPS ntfy, and optional Telegram alerts.

    With `user`, FCM goes only to that user's devices and ntfy to that user's topic (admin falls back to the
    env NTFY_TOPIC). Telegram is admin/global only.
    """
    report_url = f"{settings.normalized_base_url}/reports/{deal.id}"
    results: dict[str, bool] = {}
    is_global = user is None or user.is_admin
    user_id = user.id if user is not None else None

    if session_factory is not None and settings.firebase_configured:
        results["fcm"] = await _send_fcm(
            deal, report_url, settings, session_factory, alert_reason=alert_reason, user_id=user_id
        )

    topic = (getattr(user_settings, "ntfy_topic", "") or "").strip()
    if not topic and is_global:
        topic = settings.ntfy_topic

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=12.0)

    try:
        if settings.ntfy_base_url and topic:
            results["ntfy"] = await _send_ntfy(client, deal, report_url, settings, alert_reason=alert_reason, topic=topic)

        if is_global and settings.telegram_bot_token and settings.telegram_chat_id:
            results["telegram"] = await _send_telegram(client, deal, report_url, settings)
    finally:
        if owns_client:
            await client.aclose()

    return results


async def _send_fcm(
    deal: Deal,
    report_url: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    alert_reason: str = "High ROI Flip",
    user_id: int | None = None,
) -> bool:
    """Send high-priority, non-collapsible FCM push alerts to a user's (or all) registered Android devices."""
    app = _ensure_firebase_app(settings.firebase_service_account_path)
    if app is None:
        return False

    with session_factory() as db:
        query = select(DeviceToken.token)
        if user_id is not None:
            query = query.where(DeviceToken.user_id == user_id)
        tokens = list(db.execute(query).scalars().all())

    if not tokens:
        logger.debug("Skipping FCM for deal %s: no registered Android device tokens yet.", deal.id)
        return False

    from firebase_admin import messaging

    if alert_reason == "High ROI Flip":
        title = f"+{deal.net_roi_pct:.0f}% ROI (£{deal.net_profit_gbp:.2f} Net) — {deal.retailer}"
    else:
        title = f"{alert_reason}: £{deal.buy_price_gbp:.2f} at {deal.retailer}"
    best_line = best_exit_summary(deal.best_exit_platform, deal.best_exit_net_gbp, deal.best_exit_roi_pct)
    body = (
        f"{best_line + ' | ' if best_line else ''}{deal.title} | Buy £{deal.buy_price_gbp:.2f} → "
        f"Avg Sold £{deal.avg_sold_price_gbp:.2f}"
    )
    if deal.saturation_label:
        body += f" | {deal.saturation_label}"

    data_payload = {
        "type": "deal_alert",
        "alert_reason": alert_reason,
        "category": str(deal.category),
        "report_id": str(deal.id),
        "report_url": report_url,
        "buy_url": str(deal.buy_url or ""),
        "retailer": str(deal.retailer),
        "net_profit_gbp": f"{deal.net_profit_gbp:.2f}",
        "net_roi_pct": f"{deal.net_roi_pct:.1f}",
        "best_exit_platform": str(deal.best_exit_platform or ""),
        "best_exit_net_gbp": f"{deal.best_exit_net_gbp:.2f}" if deal.best_exit_net_gbp is not None else "",
        "best_exit_roi_pct": f"{deal.best_exit_roi_pct:.1f}" if deal.best_exit_roi_pct is not None else "",
        "best_exit_summary": best_line,
        "saturation": str(deal.saturation_label or ""),
    }

    # IMPORTANT: No collapse_key on AndroidConfig so rapid deal bursts are never collapsed/throttled
    android_cfg = messaging.AndroidConfig(
        priority="high",
        notification=messaging.AndroidNotification(
            channel_id="resell_deals_high",
            sound="default",
            click_action="FCM_PLUGIN_ACTIVITY",
        ),
    )

    stale_tokens: list[str] = []
    sent_any = False

    def _send_all() -> tuple[bool, list[str]]:
        any_ok = False
        dead: list[str] = []
        for token in tokens:
            msg = messaging.Message(
                token=token,
                notification=messaging.Notification(title=title[:120], body=body[:240]),
                data=data_payload,
                android=android_cfg,
            )
            try:
                messaging.send(msg, app=app)
                any_ok = True
            except messaging.UnregisteredError:
                dead.append(token)
            except Exception as exc:
                logger.warning("FCM send failed for token %s...: %s", token[:10], exc)
        return any_ok, dead

    sent_any, stale_tokens = await asyncio.to_thread(_send_all)

    if stale_tokens:
        with session_factory() as db:
            db.execute(delete(DeviceToken).where(DeviceToken.token.in_(stale_tokens)))
            db.commit()
        logger.info("Pruned %d unregistered FCM device token(s).", len(stale_tokens))

    if sent_any:
        logger.info("FCM push alert sent for deal %s to %d device(s).", deal.id, len(tokens) - len(stale_tokens))
    return sent_any


async def send_test_fcm(
    settings: Settings,
    session_factory: sessionmaker[Session],
    user_id: int | None = None,
) -> tuple[bool, str]:
    """Send a test FCM push notification to a user's (or all) registered Android devices."""
    app = _ensure_firebase_app(settings.firebase_service_account_path)
    if app is None:
        return False, "Firebase Admin SDK is not configured (missing firebase-service-account.json)."

    with session_factory() as db:
        query = select(DeviceToken.token)
        if user_id is not None:
            query = query.where(DeviceToken.user_id == user_id)
        tokens = list(db.execute(query).scalars().all())

    if not tokens:
        return False, "No Android devices registered yet. Open the Resell Intel APK on your phone first."

    from firebase_admin import messaging

    def _send_test() -> int:
        sent = 0
        for token in tokens:
            msg = messaging.Message(
                token=token,
                notification=messaging.Notification(
                    title="Resell Intel UK — Test Push",
                    body="Native Android FCM alerts are live! Tap to open the dashboard.",
                ),
                data={"type": "test_alert", "report_url": settings.normalized_base_url},
                android=messaging.AndroidConfig(priority="high"),
            )
            try:
                messaging.send(msg, app=app)
                sent += 1
            except Exception as exc:
                logger.warning("Test FCM failed for token %s...: %s", token[:10], exc)
        return sent

    count = await asyncio.to_thread(_send_test)
    if count > 0:
        return True, f"Test FCM push sent to {count} registered Android device(s)."
    return False, "Failed to deliver FCM push to registered device(s)."


async def send_test_ntfy(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    topic: str = "",
) -> bool:
    """Send a test notification to the given (or configured) self-hosted ntfy topic."""
    topic = topic or settings.ntfy_topic
    if not settings.ntfy_base_url or not topic:
        return False

    url = f"{settings.ntfy_base_url.rstrip('/')}/{topic.lstrip('/')}"
    headers = {
        "Title": "Resell Intel UK - Test Alert",
        "Priority": "3",
        "Tags": "white_check_mark,pound",
        "Click": settings.normalized_base_url,
        "Actions": f"view, Open Dashboard, {settings.normalized_base_url}",
    }
    if settings.ntfy_token:
        headers["Authorization"] = f"Bearer {settings.ntfy_token}"

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=10.0)
    try:
        resp = await client.post(
            url,
            content=f"Live notifications are connected! Qualifying UK flips will link directly to {settings.normalized_base_url}/reports/<id>.".encode("utf-8"),
            headers=headers,
        )
        return 200 <= resp.status_code < 300
    except httpx.HTTPError as exc:
        logger.error("Test ntfy request failed: %s", exc)
        return False
    finally:
        if owns_client:
            await client.aclose()


async def _send_ntfy(
    client: httpx.AsyncClient,
    deal: Deal,
    report_url: str,
    settings: Settings,
    *,
    alert_reason: str = "High ROI Flip",
    topic: str = "",
) -> bool:
    topic = topic or settings.ntfy_topic
    url = f"{settings.ntfy_base_url.rstrip('/')}/{topic.lstrip('/')}"
    if alert_reason == "High ROI Flip":
        title = f"+{deal.net_roi_pct:.0f}% ROI (GBP {deal.net_profit_gbp:.2f} Net) - {deal.retailer}"
    else:
        title = f"{alert_reason}: GBP {deal.buy_price_gbp:.2f} at {deal.retailer}"
    urgent = (deal.stock_urgency or "") in ("Restock", "Hot list")
    if urgent:
        title = f"{alert_reason}: +GBP {deal.net_profit_gbp:.0f} - GBP {deal.buy_price_gbp:.2f} at {deal.retailer}"
    best_line = best_exit_summary(deal.best_exit_platform, deal.best_exit_net_gbp, deal.best_exit_roi_pct)
    body = (
        f"{deal.title}\n"
        + (f"{best_line}\n" if best_line else "")
        + f"Buy: £{deal.buy_price_gbp:.2f} -> Avg Sold: £{deal.avg_sold_price_gbp:.2f}\n"
        + f"Net Profit (eBay est.): £{deal.net_profit_gbp:.2f} ({deal.net_roi_pct:.1f}% ROI)\n"
        + (f"Market: {deal.saturation_label}\n" if deal.saturation_label else "")
        + f"Report: {report_url}"
    )

    actions = [f"view, Open Deal Report, {report_url}"]
    if deal.buy_url:
        actions.append(f"view, Buy Now, {deal.buy_url}")

    headers = {
        "Title": title[:200].encode("ascii", "ignore").decode("ascii") or "Qualifying UK Flip",
        "Priority": "5" if urgent else "4",
        "Tags": "fire,moneybag",
        "Click": (deal.buy_url or report_url) if urgent else report_url,  # one tap to the shop when speed matters
        "Actions": "; ".join(actions),
    }
    if settings.ntfy_token:
        headers["Authorization"] = f"Bearer {settings.ntfy_token}"

    try:
        resp = await client.post(url, content=body.encode("utf-8"), headers=headers)
        if 200 <= resp.status_code < 300:
            logger.info("ntfy alert sent for deal %s to topic %s", deal.id, topic)
            return True
        logger.error("ntfy returned HTTP %d: %s", resp.status_code, resp.text[:200])
        return False
    except httpx.HTTPError as exc:
        logger.error("ntfy request failed for deal %s: %s", deal.id, exc)
        return False


async def _send_telegram(
    client: httpx.AsyncClient,
    deal: Deal,
    report_url: str,
    settings: Settings,
) -> bool:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    safe_title = html.escape(deal.title)
    safe_retailer = html.escape(deal.retailer)
    safe_report_url = html.escape(report_url, quote=True)

    text = (
        f"<b>Qualifying UK Flip — {safe_retailer}</b>\n"
        f"<b>{safe_title}</b>\n\n"
        f"<b>Buy:</b> £{deal.buy_price_gbp:.2f} → <b>Avg Sold:</b> £{deal.avg_sold_price_gbp:.2f}\n"
        f"<b>Net Profit:</b> £{deal.net_profit_gbp:.2f} (<b>{deal.net_roi_pct:.1f}% ROI</b>)\n\n"
        f"<a href=\"{safe_report_url}\">Open Full Deal Report</a>"
    )
    payload = {
        "chat_id": settings.telegram_chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        resp = await client.post(url, json=payload)
        if 200 <= resp.status_code < 300:
            logger.info("Telegram alert sent for deal %s", deal.id)
            return True
        logger.error("Telegram returned HTTP %d: %s", resp.status_code, resp.text[:200])
        return False
    except httpx.HTTPError as exc:
        logger.error("Telegram request failed for deal %s: %s", deal.id, exc)
        return False


async def send_admin_alert(
    settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    title: str,
    body: str,
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """System alert to the admin: their Android devices (FCM) and the admin ntfy topic."""

    sent = False
    with session_factory() as db:
        admin_ids = list(db.execute(select(User.id).where(User.is_admin.is_(True))).scalars().all())
        tokens = list(db.execute(select(DeviceToken.token).where(DeviceToken.user_id.in_(admin_ids))).scalars().all()) if admin_ids else []

    app = _ensure_firebase_app(settings.firebase_service_account_path) if tokens else None
    if app is not None:
        from firebase_admin import messaging

        def _send() -> bool:
            ok = False
            for token in tokens:
                try:
                    messaging.send(messaging.Message(
                        token=token,
                        notification=messaging.Notification(title=title[:120], body=body[:240]),
                        data={"type": "system_alert", "report_url": settings.normalized_base_url + "/settings"},
                        android=messaging.AndroidConfig(priority="high"),
                    ), app=app)
                    ok = True
                except Exception as exc:
                    logger.warning("Admin FCM alert failed for token %s...: %s", token[:10], exc)
            return ok

        sent = await asyncio.to_thread(_send)

    if settings.ntfy_base_url and settings.ntfy_topic:
        headers = {"Title": title[:120], "Priority": "4", "Tags": "warning", "Click": settings.normalized_base_url + "/settings"}
        if settings.ntfy_token:
            headers["Authorization"] = f"Bearer {settings.ntfy_token}"
        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await client.post(f"{settings.ntfy_base_url.rstrip('/')}/{settings.ntfy_topic.lstrip('/')}",
                                     content=body.encode("utf-8"), headers=headers)
            sent = sent or 200 <= resp.status_code < 300
        except httpx.HTTPError as exc:
            logger.warning("Admin ntfy alert failed: %s", exc)
        finally:
            if owns:
                await client.aclose()
    return sent


async def send_user_alert(
    settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    user_id: int,
    topic: str,
    title: str,
    body: str,
    click_url: str,
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """A non-deal alert (e.g. a raffle) to ONE user: their Android devices (FCM) and their ntfy topic."""
    sent = False
    with session_factory() as db:
        tokens = list(db.execute(select(DeviceToken.token).where(DeviceToken.user_id == user_id)).scalars().all())
    app = _ensure_firebase_app(settings.firebase_service_account_path) if tokens else None
    if app is not None:
        from firebase_admin import messaging

        def _send() -> bool:
            ok = False
            for token in tokens:
                try:
                    messaging.send(messaging.Message(
                        token=token,
                        notification=messaging.Notification(title=title[:120], body=body[:240]),
                        data={"type": "raffle", "report_url": click_url},
                        android=messaging.AndroidConfig(priority="high"),
                    ), app=app)
                    ok = True
                except Exception as exc:
                    logger.warning("User FCM alert failed for token %s...: %s", token[:10], exc)
            return ok

        sent = await asyncio.to_thread(_send)
    if settings.ntfy_base_url and topic:
        headers = {"Title": title[:120], "Priority": "4", "Tags": "tickets", "Click": click_url}
        if settings.ntfy_token:
            headers["Authorization"] = f"Bearer {settings.ntfy_token}"
        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await client.post(f"{settings.ntfy_base_url.rstrip('/')}/{topic.lstrip('/')}",
                                     content=body.encode("utf-8"), headers=headers)
            sent = sent or 200 <= resp.status_code < 300
        except httpx.HTTPError as exc:
            logger.warning("User ntfy alert failed: %s", exc)
        finally:
            if owns:
                await client.aclose()
    return sent

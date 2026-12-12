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
from app.models import Deal, DeviceToken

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
) -> dict[str, bool]:
    """Send high-priority FCM (non-collapsible), free VPS ntfy, and optional Telegram alerts."""
    report_url = f"{settings.normalized_base_url}/reports/{deal.id}"
    results: dict[str, bool] = {}

    if session_factory is not None and settings.firebase_configured:
        results["fcm"] = await _send_fcm(deal, report_url, settings, session_factory, alert_reason=alert_reason)

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=12.0)

    try:
        if settings.ntfy_base_url and settings.ntfy_topic:
            results["ntfy"] = await _send_ntfy(client, deal, report_url, settings, alert_reason=alert_reason)

        if settings.telegram_bot_token and settings.telegram_chat_id:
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
) -> bool:
    """Send high-priority, non-collapsible FCM push alerts to all registered Android devices."""
    app = _ensure_firebase_app(settings.firebase_service_account_path)
    if app is None:
        return False

    with session_factory() as db:
        tokens = list(db.execute(select(DeviceToken.token)).scalars().all())

    if not tokens:
        logger.debug("Skipping FCM for deal %s: no registered Android device tokens yet.", deal.id)
        return False

    from firebase_admin import messaging

    if alert_reason == "High ROI Flip":
        title = f"+{deal.net_roi_pct:.0f}% ROI (£{deal.net_profit_gbp:.2f} Net) — {deal.retailer}"
    else:
        title = f"{alert_reason}: £{deal.buy_price_gbp:.2f} at {deal.retailer}"
    body = (
        f"{deal.title} | Buy £{deal.buy_price_gbp:.2f} → Avg Sold £{deal.avg_sold_price_gbp:.2f} (Est. £{deal.net_profit_gbp:.2f})"
    )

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
) -> tuple[bool, str]:
    """Send a test FCM push notification to all registered Android devices."""
    app = _ensure_firebase_app(settings.firebase_service_account_path)
    if app is None:
        return False, "Firebase Admin SDK is not configured (missing firebase-service-account.json)."

    with session_factory() as db:
        tokens = list(db.execute(select(DeviceToken.token)).scalars().all())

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
) -> bool:
    """Send a test notification to the configured self-hosted ntfy topic."""
    if not settings.ntfy_base_url or not settings.ntfy_topic:
        return False

    url = f"{settings.ntfy_base_url.rstrip('/')}/{settings.ntfy_topic.lstrip('/')}"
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
) -> bool:
    url = f"{settings.ntfy_base_url.rstrip('/')}/{settings.ntfy_topic.lstrip('/')}"
    if alert_reason == "High ROI Flip":
        title = f"+{deal.net_roi_pct:.0f}% ROI (GBP {deal.net_profit_gbp:.2f} Net) - {deal.retailer}"
    else:
        title = f"{alert_reason}: GBP {deal.buy_price_gbp:.2f} at {deal.retailer}"
    body = (
        f"{deal.title}\n"
        f"Buy: £{deal.buy_price_gbp:.2f} -> Avg Sold: £{deal.avg_sold_price_gbp:.2f}\n"
        f"Net Profit: £{deal.net_profit_gbp:.2f} ({deal.net_roi_pct:.1f}% ROI)\n"
        f"Report: {report_url}"
    )

    actions = [f"view, Open Deal Report, {report_url}"]
    if deal.buy_url:
        actions.append(f"view, Buy Now, {deal.buy_url}")

    headers = {
        "Title": title[:200].encode("ascii", "ignore").decode("ascii") or "Qualifying UK Flip",
        "Priority": "4",
        "Tags": "fire,moneybag",
        "Click": report_url,
        "Actions": "; ".join(actions),
    }
    if settings.ntfy_token:
        headers["Authorization"] = f"Bearer {settings.ntfy_token}"

    try:
        resp = await client.post(url, content=body.encode("utf-8"), headers=headers)
        if 200 <= resp.status_code < 300:
            logger.info("ntfy alert sent for deal %s to topic %s", deal.id, settings.ntfy_topic)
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

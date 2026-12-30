"""Dual instant push notification dispatcher: Native Firebase FCM (non-collapsible) + Free VPS ntfy (+ optional Telegram)."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import AppSettings, Deal, DeviceToken, User
from app.services import sent_alerts
from app.services.stacking import stack_line, stack_of
from app.services.alert_tier import HIGH, HOT_URGENCY, IGNORE, SNIPER, alert_tier, is_sniper, rrp_of
from app.services.checkout import CODES_LABEL, cart_link, codes_line, codes_of
from app.services.code_price import code_note
from app.services.link_checker import link_badge
from app.services.model_check import caution
from app.services.alert_speed import age_text, is_stale, stock_confirmed
from app.services.links import ebay_sold_url
from app.services.payouts import STOCKX, VINTED, best_exit_summary
from app.services.price_basis import ASK_ESTIMATE, ASK_LABEL
from app.services.sales_speed import sales_line
from app.services.valuation import range_line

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


def _android_alert():
    """How every push arrives: loud, readable on a locked phone, and never "for this phone only", so the phone passes it on to a watch.
    No collapse_key, so a burst of deals is never folded into one."""
    from firebase_admin import messaging

    return messaging.AndroidConfig(priority="high", notification=messaging.AndroidNotification(
        channel_id="resell_deals_high", sound="default", default_vibrate_timings=True, visibility="public", local_only=False,
        click_action="FCM_PLUGIN_ACTIVITY"))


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
    if user is not None and is_global and session_factory is not None:
        with session_factory() as db:  # with several admins only the first gets the shared channels: no double alerts
            is_global = user.id == db.execute(
                select(User.id).where(User.is_admin.is_(True)).order_by(User.id.asc()).limit(1)).scalar_one_or_none()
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
            results["ntfy"] = await _send_ntfy(client, deal, report_url, settings, alert_reason=alert_reason, topic=topic, user_id=user_id, user_settings=user_settings)

        if is_global and settings.telegram_alerts_enabled and settings.telegram_bot_token and settings.telegram_chat_id:
            results["telegram"] = await _send_telegram(client, deal, report_url, settings, alert_reason=alert_reason)
        if is_global and settings.discord_alerts_enabled and discord_webhook_ok(getattr(settings, "discord_webhook_url", "")):
            results["discord"] = await _send_discord(client, deal, report_url, settings, alert_reason=alert_reason)
    finally:
        if owns_client:
            await client.aclose()

    if user_id is not None and session_factory is not None and any(results.values()):
        try:
            alert = build_deal_alert(deal, report_url, alert_reason=alert_reason, user_id=user_id, user_settings=user_settings)
            sent_alerts.keep(session_factory, user_id, "deal", alert.headline, "\n".join(alert.lines), alert.links,
                             sent_alerts.About(title=deal.title or "", url=deal.buy_url or "", price=deal.buy_price_gbp, deal_id=deal.id))
        except Exception:  # it is out: a list that cannot be written must not have it sent again
            logger.exception("Could not keep the alert for deal %s", deal.id)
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

    alert = build_deal_alert(deal, report_url, alert_reason=alert_reason, user_id=user_id)
    stack = stack_of(deal, user_id)
    title = alert.headline
    best_line = best_exit_summary(deal.best_exit_platform, deal.best_exit_net_gbp, deal.best_exit_roi_pct)
    body = " | ".join(alert.lines[1:])

    data_payload = {
        "type": "deal_alert",
        "alert_reason": alert_reason,
        "alert_tier": alert.tier,
        "ebay_sold_url": alert.sold_url,
        "category": str(deal.category),
        "report_id": str(deal.id),
        "report_url": report_url,
        "log_url": alert.log_url,
        "buy_url": str(deal.buy_url or ""),
        "cart_url": alert.cart_url,
        "voucher_code": alert.codes[0] if alert.codes else "",
        "retailer": str(deal.retailer),
        "net_profit_gbp": f"{deal.net_profit_gbp:.2f}",
        "net_roi_pct": f"{deal.net_roi_pct:.1f}",
        "raw_net_profit_gbp": f"{stack.raw_net if stack else deal.net_profit_gbp:.2f}",
        "stacked_net_profit_gbp": f"{stack.net if stack else deal.net_profit_gbp:.2f}",
        "best_exit_platform": str(deal.best_exit_platform or ""),
        "best_exit_net_gbp": f"{deal.best_exit_net_gbp:.2f}" if deal.best_exit_net_gbp is not None else "",
        "best_exit_roi_pct": f"{deal.best_exit_roi_pct:.1f}" if deal.best_exit_roi_pct is not None else "",
        "best_exit_summary": best_line,
        "saturation": str(deal.saturation_label or ""),
    }

    android_cfg = _android_alert()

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
                    body="Phone alerts work. With the phone locked, this should reach your watch too.",
                ),
                data={"type": "test_alert", "report_url": settings.normalized_base_url},
                android=_android_alert(),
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


_TOPIC = re.compile(r"[A-Za-z0-9_-]{1,64}")


def topic_ok(topic: str) -> bool:
    """A plain ntfy topic. Anything else would be read as another address, or as options, of the server's own ntfy."""
    return bool(_TOPIC.fullmatch(topic or ""))


async def send_test_ntfy(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    topic: str = "",
) -> bool:
    """Send a test notification to the given (or configured) self-hosted ntfy topic."""
    topic = (topic or settings.ntfy_topic).strip("/")
    if not settings.ntfy_base_url or not topic_ok(topic):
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


@dataclass
class DealAlert:
    """One deal alert, written once and sent the same way to every channel: short, with the links to verify it."""

    tier: str  # "high" / "watchlist"
    headline: str  # "HIGH PRIORITY: +£42 (61%) LEGO 76178 Daily Bugle"
    lines: list[str]
    buy_url: str
    sold_url: str
    report_url: str
    urgent: bool = False
    sniper: bool = False
    stale: bool = False  # posted a while ago and the shop could not confirm stock
    cart_url: str = ""  # straight to the shop's checkout (services/checkout.py)
    codes: list[str] = field(default_factory=list)  # voucher codes the post names

    @property
    def links(self) -> list[tuple[str, str]]:
        """The most useful first: ntfy shows three buttons. "Log purchase" opens the form already filled in."""
        out = [("Checkout", self.cart_url), ("Buy", self.buy_url), ("eBay sold", self.sold_url), ("Log purchase", self.log_url)]
        return [(label, url) for label, url in out if url]

    @property
    def log_url(self) -> str:
        return self.report_url.replace("/reports/", "/log/", 1) if "/reports/" in self.report_url else ""


def _stock_line(deal: Deal) -> str:
    if stock_confirmed(deal):
        return "In stock (just checked)"
    badge = link_badge(deal)
    if badge is not None:
        return badge["label"]
    urgency = (deal.stock_urgency or "").strip()
    return {"Restock": "Back in stock", "Hot list": "Posted as in stock"}.get(urgency, urgency) or "Not confirmed"


def _elsewhere(deal: Deal, user_id: int | None) -> str:
    """"Best on Vinted UK: +£28.50 / 63% ROI" when it has sold there for more. Without sales of its own the figure for Vinted is eBay's price."""
    if deal.best_exit_net_gbp is None or not (deal.best_exit_platform == STOCKX or deal.best_exit_platform == VINTED and deal.vinted_price_gbp):
        return ""
    stack = stack_of(deal, user_id, best_exit=True)
    return best_exit_summary(deal.best_exit_platform, *((stack.raw_net, stack.raw_roi) if stack else (deal.best_exit_net_gbp, deal.best_exit_roi_pct)))


def build_deal_alert(deal: Deal, report_url: str, *, alert_reason: str = "High ROI Flip", user_id: int | None = None, user_settings: AppSettings | None = None) -> DealAlert:
    """Name, price, RRP, estimated profit and stock in four short lines, plus buy and eBay-sold links. The profit is the raw one on
    eBay, the same as on the card; with a gift card or cashback at this shop (of ``user_id``, or of whoever prices the shared deals) the
    stacked one follows, and another place to sell it only when that has sales of its own."""
    tier = alert_tier(deal)
    net, roi = deal.net_profit_gbp, deal.net_roi_pct
    if (stack := stack_of(deal, user_id)) is not None:
        net, roi = stack.raw_net, stack.raw_roi
    stale = is_stale(deal)
    check_first, model_warning = caution(deal)
    sniper = is_sniper(deal, user_settings) and not stale and not check_first
    # an unproven model opens the report, not the shop, however fast the stock moves
    urgent = (sniper or (deal.stock_urgency or "") in HOT_URGENCY) and not stale and not check_first
    label = "SNIPER" if sniper else (tier.label if tier.name != IGNORE else alert_reason)
    if alert_reason not in ("High ROI Flip", "") and not sniper and (tier.name != HIGH or deal.stock_urgency in HOT_URGENCY):
        label = alert_reason  # a category alert the user asked for, or a gem
    if check_first:
        label = "CHECK MODEL FIRST"
    if sniper:
        headline = f"SNIPER: +£{net:.0f} ({roi:.0f}%) £{deal.buy_price_gbp:.2f} -> £{deal.avg_sold_price_gbp:.2f} - {deal.title[:65]}"
    else:
        headline = f"{label}: +£{net:.0f} ({roi:.0f}%) buy £{deal.buy_price_gbp:.2f} - {deal.title[:70]}"
    rrp = rrp_of(deal)
    price_line = f"Buy £{deal.buy_price_gbp:.2f} at {deal.retailer}"
    if rrp:
        price_line += f" · RRP £{rrp:.2f} ({(1 - deal.buy_price_gbp / rrp) * 100:.0f}% off)"
    profit_line = (
        f"Raw profit £{net:.2f} ({roi:.0f}% ROI) · {stacked}"
        if (stacked := stack_line(deal, user_id))
        else f"Est. profit £{net:.2f} ({roi:.0f}% ROI)"
    ) + f" · sells about £{deal.avg_sold_price_gbp:.2f} on eBay UK"
    lines = [
        deal.title[:120],
        price_line,
        *([f"Buy £{deal.buy_price_gbp:.2f} -> eBay Median £{deal.avg_sold_price_gbp:.2f} -> Net +£{net:.2f} ({roi:.0f}% ROI)"] if sniper else []),
        profit_line,
        f"Stock: {_stock_line(deal)}" + (f" · posted {age_text(deal.posted_at)}" if deal.posted_at else "") + (f" · {tier.why}" if tier.why else ""),
    ]
    if worth := range_line(deal):
        lines.append(worth)
    if elsewhere := _elsewhere(deal, user_id):
        lines.append(elsewhere)
    if deal.price_basis == ASK_ESTIMATE:
        lines.append(f"⚠ {ASK_LABEL}: shop prices, not real sales")
    if sales := sales_line(deal):
        lines.append(sales)
    if deal.live_line:
        lines.append(deal.live_line)
    codes = codes_of(deal)
    if needs_code := codes_line(codes) or code_note(deal):
        lines.insert(2, needs_code)
    if model_warning:
        lines.append(model_warning)  # an unproven model is in the headline too
    if getattr(deal, "price_signal", ""):
        lines.append(deal.price_signal)
    return DealAlert(tier=tier.name, headline=headline, lines=lines, buy_url=deal.buy_url or "",
                     sold_url=ebay_sold_url(deal), report_url=report_url,
                     urgent=urgent, sniper=sniper, stale=stale, cart_url=cart_link(deal), codes=codes)


def _header_url(url: str, in_list: bool = False) -> str:
    """An address as an HTTP header can carry it: plain ASCII, and without the commas and semicolons that end an entry in ntfy's list."""
    return quote(url, safe="%/:=&?~#+!$'()*@[]" + ("" if in_list else ",;"))


def _ntfy_actions(links: list[tuple[str, str]], codes: list[str] | None = None) -> str:
    """ntfy's three buttons. A voucher code gets the second one, right after the link to buy, and copies itself when tapped."""
    buttons = [f"view, {label}, {_header_url(url, in_list=True)}" for label, url in links]
    if codes:
        buttons.insert(1, f"copy, Copy {codes[0]}, {codes[0]}")  # letters, digits, "-" and "_" only: see checkout.voucher_codes
    return "; ".join(buttons[:3])


async def _post_ntfy(client: httpx.AsyncClient, url: str, body: str, headers: dict[str, str], links: list[tuple[str, str]]) -> httpx.Response:
    """Send one ntfy alert. A server older than 2.17 does not know the copy button and refuses the whole message, so it then goes
    again with the other buttons: the code is in the text too."""
    resp = await client.post(url, content=body.encode("utf-8"), headers=headers)
    if resp.status_code == 400 and "copy, " in headers.get("Actions", ""):
        resp = await client.post(url, content=body.encode("utf-8"), headers={**headers, "Actions": _ntfy_actions(links)})
    return resp


def _ascii(text: str) -> str:
    """"Pokémon" as "Pokemon", and plain dashes, quotes and dots for the printed ones."""
    text = text.replace("£", "GBP ").translate({ord(c): plain for chars, plain in (("‐‑‒–—−", "-"), ("‘’´", "'"), ("“”", '"'), ("×", "x"), ("…", "...")) for c in chars})
    return unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode("ascii")


def _header_title(text: str, most: int) -> str:
    """A title as an HTTP header can carry it. One that ends in a blank (a name cut right after a word, or a trademark sign taken off)
    is refused before it is sent, and the alert is lost."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", _ascii(text)).split())[:most].rstrip()


async def _send_ntfy(
    client: httpx.AsyncClient,
    deal: Deal,
    report_url: str,
    settings: Settings,
    *,
    alert_reason: str = "High ROI Flip",
    topic: str = "",
    user_id: int | None = None,
    user_settings: AppSettings | None = None,
) -> bool:
    topic = (topic or settings.ntfy_topic).strip("/")
    if not topic_ok(topic):
        return False
    url = f"{settings.ntfy_base_url.rstrip('/')}/{topic}"
    alert = build_deal_alert(deal, report_url, alert_reason=alert_reason, user_id=user_id, user_settings=user_settings)
    priority = "2" if alert.stale else "5" if (alert.sniper or alert.urgent) else "4" if alert.tier == HIGH else "3"
    tags = "dart,rotating_light,fire" if alert.sniper else "rotating_light,moneybag" if alert.tier == HIGH else "eyes"
    headers = {
        "Title": _header_title(alert.headline, 200) or "Qualifying UK Flip",
        "Priority": priority,
        "Tags": tags,
        "Click": _header_url(report_url),  # a tap opens it in the app; the checkout and the shop are the buttons below it
        "Actions": _ntfy_actions(alert.links, alert.codes),
    }
    if settings.ntfy_token:
        headers["Authorization"] = f"Bearer {settings.ntfy_token}"
    body = "\n".join(alert.lines[1:] + [f"Report: {report_url}"])

    try:
        resp = await _post_ntfy(client, url, body, headers, alert.links)
        if 200 <= resp.status_code < 300:
            logger.info("ntfy alert sent for deal %s to topic %s", deal.id, topic)
            return True
        logger.error("ntfy returned HTTP %d: %s", resp.status_code, resp.text[:200])
        return False
    except (httpx.HTTPError, UnicodeError) as exc:
        logger.error("ntfy request failed for deal %s: %s", deal.id, exc)
        return False


def _tap_to_copy(line: str, codes: list[str]) -> str:
    """Telegram copies what stands in <code> when it is tapped."""
    if line.startswith(CODES_LABEL):
        for code in codes:
            line = re.sub(rf"(?<![\w>-]){re.escape(code)}(?![\w<-])", f"<code>{code}</code>", line, count=1)
    return line


async def _send_telegram(
    client: httpx.AsyncClient,
    deal: Deal,
    report_url: str,
    settings: Settings,
    *,
    alert_reason: str = "High ROI Flip",
) -> bool:
    alert = build_deal_alert(deal, report_url, alert_reason=alert_reason)
    links = " · ".join(f'<a href="{html.escape(link, quote=True)}">{html.escape(label)}</a>'
                       for label, link in [*alert.links, ("Report", report_url)])
    text = f"<b>{html.escape(alert.headline)}</b>\n" + "\n".join(_tap_to_copy(html.escape(x), alert.codes) for x in alert.lines[1:]) + f"\n{links}"
    return await send_telegram_text(client, settings, text, what=f"deal {deal.id}")


async def send_telegram_text(client: httpx.AsyncClient, settings: Settings, text: str, *, what: str = "message") -> bool:
    """One HTML message to the configured Telegram chat. The bot token is never logged."""
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return False
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    payload = {"chat_id": settings.telegram_chat_id, "text": text[:3900], "parse_mode": "HTML",
               "disable_web_page_preview": True}
    try:
        resp = await client.post(url, json=payload)
        if 200 <= resp.status_code < 300:
            logger.info("Telegram alert sent for %s", what)
            return True
        logger.error("Telegram returned HTTP %d for %s", resp.status_code, what)
        return False
    except httpx.HTTPError as exc:
        logger.error("Telegram request failed for %s: %s", what, exc.__class__.__name__)
        return False


def discord_webhook_ok(url: str) -> bool:
    """Only real Discord webhook addresses are ever posted to."""
    return bool(re.match(r"^https://(?:discord\.com|discordapp\.com)/api/webhooks/\d+/[\w-]+$", (url or "").strip()))


async def send_discord_text(client: httpx.AsyncClient, settings: Settings, *, title: str, body: str,
                            links: list[tuple[str, str]] | None = None, high: bool = False,
                            what: str = "message") -> bool:
    """One embed to the user's own Discord webhook. The webhook address is never logged."""
    url = (getattr(settings, "discord_webhook_url", "") or "").strip()
    if not discord_webhook_ok(url):
        return False
    link_line = " · ".join(f"[{label}]({link})" for label, link in (links or []) if link)
    embed = {"title": title[:250], "description": (body + ("\n" + link_line if link_line else ""))[:3900],
             "color": 0xE11D48 if high else 0x10B981}
    try:
        resp = await client.post(url, json={"username": "Resell Intel", "embeds": [embed], "allowed_mentions": {"parse": []}})
        if 200 <= resp.status_code < 300:
            logger.info("Discord alert sent for %s", what)
            return True
        logger.error("Discord webhook returned HTTP %d for %s", resp.status_code, what)
        return False
    except httpx.HTTPError as exc:
        logger.error("Discord webhook failed for %s: %s", what, exc.__class__.__name__)
        return False


async def _send_discord(client: httpx.AsyncClient, deal: Deal, report_url: str, settings: Settings, *,
                        alert_reason: str = "High ROI Flip") -> bool:
    alert = build_deal_alert(deal, report_url, alert_reason=alert_reason)
    return await send_discord_text(client, settings, title=alert.headline, body="\n".join(alert.lines[1:]),
                                   links=[*alert.links, ("Report", report_url)], high=alert.tier == HIGH,
                                   what=f"deal {deal.id}")


async def send_admin_alert(
    settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    title: str,
    body: str,
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """System alert to the admin: their Android devices (FCM), the admin ntfy topic, and their Telegram and Discord when set up."""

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
                        android=_android_alert(),
                    ), app=app)
                    ok = True
                except Exception as exc:
                    logger.warning("Admin FCM alert failed for token %s...: %s", token[:10], exc)
            return ok

        sent = await asyncio.to_thread(_send)

    if settings.ntfy_base_url and topic_ok(settings.ntfy_topic.strip("/")):
        headers = {"Title": _header_title(title, 120), "Priority": "4", "Tags": "warning", "Click": settings.normalized_base_url + "/settings"}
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
    if settings.telegram_alerts_enabled or settings.discord_alerts_enabled:
        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=10.0)
        try:
            if settings.telegram_alerts_enabled:
                sent = await send_telegram_text(client, settings, f"<b>{html.escape(title)}</b>\n{html.escape(body)}", what="a system alert") or sent
            if settings.discord_alerts_enabled:
                sent = await send_discord_text(client, settings, title=title, body=body, links=[("Settings", settings.normalized_base_url + "/settings")], what="a system alert") or sent
        finally:
            if owns:
                await client.aclose()
    return sent


URGENT = {"watchlist", "auction"}  # an auction about to end is over by the time a quiet alert is seen; "auctions" is the daily list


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
    links: list[tuple[str, str]] | None = None,
    kind: str = "raffle",
    also_admin_channels: bool = False,
    codes: list[str] | None = None,
    about: sent_alerts.About | None = None,
) -> bool:
    """A non-deal alert (a raffle, a watchlist hit) to ONE user: their Android devices (FCM) and their ntfy topic.

    ``links`` become buttons on the ntfy alert (at most three), with one that copies the first of ``codes``. ``also_admin_channels`` adds the admin's Telegram
    chat and Discord webhook when those are set up. It is kept in the app under "Past alerts" (services/sent_alerts.py); with ``about.open_here`` a tap opens it
    there, else ``click_url``.
    """
    links = [(label, url) for label, url in (links or []) if url]
    ours = [("See it in the app", click_url)] if click_url.startswith(settings.normalized_base_url + "/") and click_url not in [url for _, url in links] else []
    number = sent_alerts.keep(session_factory, user_id, kind, title, body, links + ours, about)
    if number and about is not None and about.open_here:
        click_url = f"{settings.normalized_base_url}/alerts/sent?show={number}"
    sent = await _send_user_alert(settings, session_factory, user_id=user_id, topic=topic, title=title, body=body, click_url=click_url, http_client=http_client,
                                  links=links, kind=kind, also_admin_channels=also_admin_channels, codes=codes)
    if number and not sent:  # not when it was stopped half way: the phone may have it by then
        sent_alerts.unsent(session_factory, number)
    return sent


async def _send_user_alert(settings: Settings, session_factory: sessionmaker[Session], *, user_id: int, topic: str, title: str, body: str, click_url: str,
                           http_client: httpx.AsyncClient | None, links: list[tuple[str, str]], kind: str, also_admin_channels: bool, codes: list[str] | None) -> bool:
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
                        data={"type": kind, "report_url": click_url, "cart_url": next((u for label, u in links if label == "Checkout"), ""),
                              "buy_url": next((u for label, u in links if label == "Buy"), ""),
                              "voucher_code": codes[0] if codes else ""},
                        android=_android_alert(),
                    ), app=app)
                    ok = True
                except Exception as exc:
                    logger.warning("User FCM alert failed for token %s...: %s", token[:10], exc)
            return ok

        sent = await asyncio.to_thread(_send)
    if settings.ntfy_base_url and topic_ok(topic := topic.strip("/")):
        headers = {"Title": _header_title(title, 120), "Priority": "5" if kind in URGENT else "4",
                   "Tags": "eyes" if kind == "watchlist" else "hourglass" if kind in ("auction", "auctions") else "tickets", "Click": _header_url(click_url)}
        if links:
            headers["Actions"] = _ntfy_actions(links, codes)
        if settings.ntfy_token:
            headers["Authorization"] = f"Bearer {settings.ntfy_token}"
        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await _post_ntfy(client, f"{settings.ntfy_base_url.rstrip('/')}/{topic.lstrip('/')}", body, headers, links)
            sent = sent or 200 <= resp.status_code < 300
        except (httpx.HTTPError, UnicodeError) as exc:
            logger.warning("User ntfy alert failed: %s", exc)
        finally:
            if owns:
                await client.aclose()
    if also_admin_channels:
        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=10.0)
        links = links if click_url in [u for _, u in links] else [*links, ("See it in the app", click_url)]
        try:
            if settings.telegram_alerts_enabled:
                link_html = " · ".join(f'<a href="{html.escape(u, quote=True)}">{html.escape(l)}</a>' for l, u in links)
                lines = "\n".join(_tap_to_copy(html.escape(line), codes or []) for line in body.split("\n"))
                text = f"<b>{html.escape(title)}</b>\n{lines}" + (f"\n{link_html}" if link_html else "")
                sent = await send_telegram_text(client, settings, text, what=kind) or sent
            if settings.discord_alerts_enabled:
                sent = await send_discord_text(client, settings, title=title, body=body, links=links,
                                               high=kind in URGENT, what=kind) or sent
        finally:
            if owns:
                await client.aclose()
    return sent

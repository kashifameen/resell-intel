"""Ingestion endpoint (POST /api/ingest) with X-API-Key auth, filtering, and 24h dedup."""

from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, Header, HTTPException, Request, status

from app.schemas import ForwarderHeartbeat, IngestPayload
from app.services.normalizer import (
    claim_lead_if_new,
    is_ignored_channel,
    normalize_ingest_payload,
)
from app.services.worker import get_or_create_runtime_settings

logger = logging.getLogger("resell-intel.ingest")

router = APIRouter(prefix="/api", tags=["ingest"])


def _require_api_key(request: Request, x_api_key: str | None) -> None:
    settings = request.app.state.settings
    if not x_api_key or not hmac.compare_digest(x_api_key, settings.ingest_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key header.",
        )


@router.post("/forwarder/heartbeat", status_code=status.HTTP_202_ACCEPTED)
async def forwarder_heartbeat(
    payload: ForwarderHeartbeat,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    """The LXC forwarder reports in every 60s; silence for 15 min alerts the admin."""
    _require_api_key(request, x_api_key)
    monitor = request.app.state.forwarder_monitor
    monitor.record_heartbeat(payload.model_dump())
    await monitor.check()  # sends the "back online" alert straight away
    return {"status": "ok"}


@router.post("/ingest", status_code=status.HTTP_202_ACCEPTED)
async def ingest_discord_message(
    payload: IngestPayload,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    settings = request.app.state.settings
    _require_api_key(request, x_api_key)
    request.app.state.forwarder_monitor.record_ingest()

    session_factory = request.app.state.session_factory
    worker_pool = request.app.state.worker_pool

    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings)
        if is_ignored_channel(payload.channel_name, runtime_settings.ignored_channel_set):
            return {"status": "ignored", "reason": "ignored_channel"}

        lead, ignore_reason = normalize_ingest_payload(payload)
        if lead is None:
            return {"status": "ignored", "reason": ignore_reason or "filtered"}

        if not claim_lead_if_new(db, lead):
            return {"status": "ignored", "reason": "duplicate_24h"}

    queued = worker_pool.enqueue_nowait(lead)
    if not queued:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Analysis queue is temporarily full.",
        )

    logger.info("Queued lead from #%s (%s)", lead.channel_name, lead.canonical_url or lead.item_fingerprint[:60])
    return {
        "status": "queued",
        "dedup_hash": lead.dedup_hash,
        "channel_name": lead.channel_name,
    }

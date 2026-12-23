"""Device registration router (POST /api/devices) for Capacitor Android FCM tokens."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from app.auth import get_current_user
from app.models import DeviceToken
from app.schemas import DeviceRegisterRequest

logger = logging.getLogger("resell-intel.devices")

router = APIRouter(prefix="/api", tags=["devices"])
MAX_DEVICES = 20


@router.post("/devices", status_code=status.HTTP_200_OK)
async def register_device(payload: DeviceRegisterRequest, request: Request) -> dict:
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to register push device.",
        )

    token = payload.token.strip()
    platform = (payload.platform or "android").strip().lower()[:32]
    session_factory = request.app.state.session_factory

    with session_factory() as db:
        existing = db.execute(select(DeviceToken).where(DeviceToken.token == token)).scalar_one_or_none()
        if existing is not None:
            existing.user_id = user.id  # a phone re-registering after a different sign-in moves to that user
            existing.platform = platform
            existing.last_seen_at = datetime.now(timezone.utc)
            db.commit()
            return {"status": "updated", "platform": platform}

        own = db.execute(select(DeviceToken).where(DeviceToken.user_id == user.id).order_by(DeviceToken.last_seen_at.desc())).scalars().all()
        for old in own[MAX_DEVICES - 1:]:  # the phones not seen for longest make room
            db.delete(old)
        db.add(DeviceToken(token=token, platform=platform, user_id=user.id))
        db.commit()

    logger.info("Registered new %s FCM device token (prefix=%s...)", platform, token[:12])
    return {"status": "registered", "platform": platform}

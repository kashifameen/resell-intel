"""Read-only list of leads waiting for Claude's hourly catch-up (no secrets: the same posts the dashboard shows)."""

from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/api/backlog")
async def backlog(request: Request, limit: int = 25) -> dict:
    store = request.app.state.claude_backlog
    pending = store.pending(limit) if store.settings.backlog_enabled else []
    return {
        "ai_paused": bool(store.ai_paused()),
        "pending_count": len(pending),
        "pending": pending,
        "valuation_issue": f"{store.settings.radar_feed_repo}#{store.settings.backlog_feed_issue}",
    }

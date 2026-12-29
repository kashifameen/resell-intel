"""Monthly Gemini budget: estimate what each call costs and stop calling before the cap is reached.

Costs are estimates from the token counts Gemini reports on every response (``usage_metadata``) plus a flat
fee per Google Search grounding query, at the rates in Settings. They are close, not exact: the AI Studio
Spend page is the authority.

The cap is spread over the month: today's allowance = (budget - spent before today) / days left including
today, released evenly hour by hour (UTC) so deals keep coming all day. Unused money rolls forward: a
share of what earlier days left unspent (``ai_carry_forward_share``) can be used today at any hour, and
the month can never exceed the budget. Search fees may use at most
``ai_search_budget_share`` of the day's allowance, so the cheap calls (identification, photo match, which
price deals from eBay sold listings) always keep the rest; every call stops at 100%.
"""

from __future__ import annotations

import asyncio
import calendar
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import AIUsageDay

logger = logging.getLogger("resell_intel.ai_budget")


class AIBudgetExceeded(RuntimeError):
    """Raised before a Gemini call that today's allowance can't cover."""

    def __init__(self, kind: str) -> None:
        self.kind = kind  # "search" (grounded searches paused) or "all" (every AI call paused)
        super().__init__(f"AI budget reached for today ({kind})")


class NoSalesFound(AIBudgetExceeded):
    """There are no eBay sales to price a product from, and no web search to ask instead. ``why``: in words for the user."""

    def __init__(self, title: str, why: str) -> None:
        super().__init__("search")
        self.title, self.why = title, why


class SearchesOff(AIBudgetExceeded):
    """A Google search was asked for while they are switched off (AI_WEB_SEARCH_ENABLED)."""

    def __init__(self) -> None:
        super().__init__("search")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def response_usage(response: Any, *, searched: bool) -> tuple[int, int, int]:
    """(input_tokens, output_tokens, search_queries) from a google-genai response; tolerant of fakes."""
    meta = getattr(response, "usage_metadata", None)
    tokens_in = _int(getattr(meta, "prompt_token_count", 0)) + _int(getattr(meta, "tool_use_prompt_token_count", 0))
    tokens_out = _int(getattr(meta, "candidates_token_count", 0)) + _int(getattr(meta, "thoughts_token_count", 0))
    searches = 0
    if searched:
        queries = 0
        for cand in getattr(response, "candidates", None) or []:
            gm = getattr(cand, "grounding_metadata", None)
            queries += len(getattr(gm, "web_search_queries", None) or [])
        searches = max(queries, 1)  # billed per query on newer models; never count a grounded call as free
    return tokens_in, tokens_out, searches


class AIBudget:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session] | None = None,
        alert: Callable[[str, str], Awaitable[Any]] | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.alert = alert
        self.clock = clock
        self._day = ""
        self._before_today = 0.0  # this month's spend on earlier days
        self._today = AIUsageDay(day="", calls=0, searches=0, input_tokens=0, output_tokens=0, cost_usd=0.0, blocked=0)
        self._alerted: set[str] = set()
        self._roll()

    # -- bookkeeping -------------------------------------------------------------------------------------
    def _roll(self) -> None:
        today = self.clock().strftime("%Y-%m-%d")
        if today == self._day:
            return
        self._day = today
        self._alerted.clear()
        month = today[:7]
        self._before_today = 0.0
        self._today = AIUsageDay(day=today, calls=0, searches=0, input_tokens=0, output_tokens=0, cost_usd=0.0, blocked=0)
        if self.session_factory is None:
            return
        try:
            with self.session_factory() as db:
                rows = db.execute(select(AIUsageDay).where(AIUsageDay.day.like(f"{month}-%"))).scalars().all()
                for row in rows:
                    if row.day == today:
                        for col in ("calls", "searches", "input_tokens", "output_tokens", "cost_usd", "blocked"):
                            setattr(self._today, col, getattr(row, col))
                    elif row.day < today:
                        self._before_today += float(row.cost_usd or 0.0)
        except Exception as exc:  # budget bookkeeping must never take the pipeline down
            logger.warning("Could not load AI usage history: %s", exc)

    def _save(self) -> None:
        if self.session_factory is None:
            return
        try:
            with self.session_factory() as db:
                row = db.get(AIUsageDay, self._today.day)
                if row is None:
                    row = AIUsageDay(day=self._today.day)
                    db.add(row)
                for col in ("calls", "searches", "input_tokens", "output_tokens", "cost_usd", "blocked"):
                    setattr(row, col, getattr(self._today, col))
                db.commit()
        except Exception as exc:
            logger.warning("Could not save AI usage: %s", exc)

    # -- budget maths ------------------------------------------------------------------------------------
    def month_budget(self) -> float:
        """This month's cap: AI_BUDGET_MONTH_OVERRIDES ("2026-12=6") wins over AI_MONTHLY_BUDGET_USD."""
        key = self.clock().strftime("%Y-%m")
        for item in (self.settings.ai_budget_month_overrides or "").split(","):
            month, _, value = item.partition("=")
            if month.strip() == key:
                try:
                    return max(float(value), 0.0)
                except ValueError:
                    logger.warning("Bad AI_BUDGET_MONTH_OVERRIDES entry %r", item)
        return self.settings.ai_monthly_budget_usd

    @property
    def capped(self) -> bool:
        return self.month_budget() > 0

    def _days(self) -> tuple[int, int]:
        now = self.clock()
        return now.day, calendar.monthrange(now.year, now.month)[1]

    def carry_forward(self) -> float:
        """Money the earlier days of this month left unspent against an even pace (0 when on or over pace).

        Without this, a quiet first half of the month only trickles back in over the remaining days, so
        the month ends well under its cap while busy hours are still being blocked.
        """
        day, days_in_month = self._days()
        share = min(max(getattr(self.settings, "ai_carry_forward_share", 0.0) or 0.0, 0.0), 1.0)
        if share <= 0:
            return 0.0
        even_pace = self.month_budget() * (day - 1) / days_in_month
        return max(even_pace - self._before_today, 0.0)

    def catch_up_today(self) -> float:
        """The part of the carry-forward that today may spend at any hour, on top of the even daily share."""
        day, days_in_month = self._days()
        carry = self.carry_forward()
        if carry <= 0:
            return 0.0
        share = min(max(self.settings.ai_carry_forward_share, 0.0), 1.0)
        return carry * max(share, 1 / max(days_in_month - day + 1, 1))

    def allowance_today(self) -> float:
        day, days_in_month = self._days()
        remaining = max(self.month_budget() - self._before_today, 0.0)
        days_left = max(days_in_month - day + 1, 1)
        carry = self.carry_forward()
        if carry <= 0:
            return remaining / days_left
        # (remaining - carry) is the even pace for the days left; the catch-up is added on top. Never more
        # than what is left of the month, so the monthly cap stays hard.
        return min((remaining - carry) / days_left + self.catch_up_today(), remaining)

    def allowance_so_far(self) -> float:
        """Today's allowance released hour by hour (UTC), so a busy night can't use up the whole day.

        The catch-up from earlier quiet days is not paced: it is there from midnight, which is what lets a
        burst of good posts be analysed straight away.
        """
        today = self.allowance_today()
        catch_up = min(self.catch_up_today(), today)
        return catch_up + (today - catch_up) * min((self.clock().hour + 1) / 24, 1.0)

    def used_share(self) -> float:
        """Today's spend as a share of the allowance released so far (0 when uncapped)."""
        self._roll()
        if not self.capped:
            return 0.0
        released = self.allowance_so_far()
        return self._today.cost_usd / released if released > 0 else 1.0

    def can_call(self, *, search: bool) -> bool:
        self._roll()
        if not self.capped:
            return True
        allowance = self.allowance_so_far()
        if self._today.cost_usd >= allowance:
            return False
        if search:  # search fees get at most their share, so cheap eBay-priced analyses always have room
            share = min(max(self.settings.ai_search_budget_share, 0.0), 1.0)
            return self._today.searches * self.settings.ai_search_usd < allowance * share
        return True

    def check(self, *, search: bool) -> None:
        """Raise AIBudgetExceeded instead of making a call today's allowance can't cover."""
        if self.can_call(search=search):
            return
        kind = "search" if search and self.can_call(search=False) else "all"
        self._today.blocked += 1
        self._save()
        self._notify(kind)
        raise AIBudgetExceeded(kind)

    def rates(self, model: str) -> tuple[float, float]:
        """($/1M input, $/1M output) for a model: the research model is dearer than the extraction model."""
        s = self.settings
        if model and model == s.gemini_research_model and model != s.gemini_extraction_model:
            return s.ai_research_input_usd_per_m, s.ai_research_output_usd_per_m
        return s.ai_input_usd_per_m, s.ai_output_usd_per_m

    def record(self, response: Any, *, searched: bool, model: str = "") -> float:
        """Add one Gemini response's estimated cost to today's total; returns that cost in USD."""
        self._roll()
        tokens_in, tokens_out, searches = response_usage(response, searched=searched)
        rate_in, rate_out = self.rates(model)
        cost = tokens_in / 1e6 * rate_in + tokens_out / 1e6 * rate_out + searches * self.settings.ai_search_usd
        t = self._today
        t.calls += 1
        t.searches += searches
        t.input_tokens += tokens_in
        t.output_tokens += tokens_out
        t.cost_usd = round(t.cost_usd + cost, 6)
        self._save()
        return cost

    def _notify(self, kind: str) -> None:
        if kind in self._alerted or self.alert is None:
            return
        self._alerted.add(kind)
        allowance = self.allowance_today()
        if kind == "search":
            title = "AI searches paused for now"
            body = (
                f"Gemini spend today is ${self._today.cost_usd:.2f} of a ${allowance:.2f} daily allowance "
                f"(${self.month_budget():.0f}/month). Deals priced from eBay sold listings still come "
                "through; ones that would need a Google search are skipped until more allowance is released."
            )
        else:
            title = "AI analysis paused for now"
            body = (
                f"Gemini spend today reached ${self._today.cost_usd:.2f}, the full daily allowance "
                f"(${self.month_budget():.0f}/month) released so far. New Discord posts are skipped until "
                "the next hour's allowance. Watching fewer channels (WATCH_CHANNEL_IDS) gets more deals from the budget."
            )
        try:
            asyncio.get_running_loop().create_task(self.alert(title, body))
        except RuntimeError:  # no running loop (sync tests/scripts)
            pass

    def status(self) -> dict[str, Any]:
        self._roll()
        day, days_in_month = self._days()
        spent_month = self._before_today + self._today.cost_usd
        allowance = self.allowance_today()
        return {
            "budget_usd_month": self.month_budget(),
            "spent_usd_month": round(spent_month, 4),
            "projected_usd_month": round(spent_month / day * days_in_month, 2) if day else 0.0,
            "allowance_usd_today": round(allowance, 4) if self.capped else None,
            "allowance_usd_so_far": round(self.allowance_so_far(), 4) if self.capped else None,
            "carry_forward_usd": round(self.carry_forward(), 4) if self.capped else None,
            "catch_up_usd_today": round(self.catch_up_today(), 4) if self.capped else None,
            "spent_usd_today": round(self._today.cost_usd, 4),
            "calls_today": self._today.calls,
            "searches_today": self._today.searches,
            "input_tokens_today": self._today.input_tokens,
            "output_tokens_today": self._today.output_tokens,
            "blocked_today": self._today.blocked,
            "web_search": bool(self.settings.ai_web_search_enabled),
            "searches_paused": bool(self.settings.ai_web_search_enabled) and not self.can_call(search=True),
            "paused": not self.can_call(search=False),
        }

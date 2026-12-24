"""Which backups stay: everything from the last two days, then one a day, one a week and one a month."""

from __future__ import annotations

from datetime import datetime, timedelta

from app.backup.archive import made_at


def to_delete(names: list[str], now: datetime, *, daily: int = 7, weekly: int = 4, monthly: int = 6) -> list[str]:
    """Names that are no longer needed. Files that are not backups are never named, and the newest one always stays.

    One dated later than now was made while a clock was wrong. It stays too, and does not take the place of a real one."""
    dated = sorted(((when, n) for n in names if (when := made_at(n)) is not None and when <= now), reverse=True)
    kept = {n for when, n in dated[:1]} | {n for when, n in dated if when > now - timedelta(hours=48)}
    for limit, period in ((daily, "%Y-%m-%d"), (weekly, "%G-%V"), (monthly, "%Y-%m")):
        periods: dict[str, str] = {}
        for when, n in dated:
            periods.setdefault(when.strftime(period), n)  # the newest of each
        kept |= set(list(periods.values())[:max(0, limit)])
    return [n for _, n in dated if n not in kept]

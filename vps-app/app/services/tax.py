"""UK tax-year helpers and HMRC Trading Allowance thresholds."""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")
# Trading Allowance by tax year start: £1,000 through 2026/27 (ends 5 April 2027), £3,000 from 2027/28. The allowance itself rises, not
# only the limit for a tax return. Announced on 28 October 2026, for the Finance Bill 2026-27:
# https://www.gov.uk/government/publications/income-tax-increasing-the-trading-allowance/increasing-the-trading-allowance
TRADING_ALLOWANCE_INCREASE_START_YEAR = 2027
TRADING_ALLOWANCE_LEGACY_GBP = 1000.0
TRADING_ALLOWANCE_NEW_GBP = 3000.0


def uk_day(value: date | datetime) -> date:
    """The day it was in the UK: half past midnight on 6 April is the new tax year, though it is still 5 April in UTC.
    (A date typed into a form is kept as midnight UTC, which is the same day here all year.)"""
    if isinstance(value, datetime):
        return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).astimezone(UK).date()
    return value


def uk_today() -> date:
    return datetime.now(UK).date()


def tax_year_start_year(value: date | datetime) -> int:
    """Return the calendar year in which the UK tax year containing `value` started (6 April)."""
    d = uk_day(value)
    return d.year if (d.month, d.day) >= (4, 6) else d.year - 1


def uk_tax_year_label(value: date | datetime) -> str:
    start = tax_year_start_year(value)
    return f"{start}/{str(start + 1)[-2:]}"


def tax_year_bounds(start_year: int) -> tuple[date, date]:
    return date(start_year, 4, 6), date(start_year + 1, 4, 5)


def trading_allowance_gbp(start_year: int) -> float:
    return TRADING_ALLOWANCE_NEW_GBP if start_year >= TRADING_ALLOWANCE_INCREASE_START_YEAR else TRADING_ALLOWANCE_LEGACY_GBP


def parse_tax_year_label(label: str) -> int | None:
    try:
        return int((label or "").split("/")[0])
    except (ValueError, IndexError):
        return None

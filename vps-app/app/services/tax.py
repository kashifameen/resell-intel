"""UK tax-year helpers and HMRC Trading Allowance thresholds."""

from __future__ import annotations

from datetime import date, datetime, timezone

# Trading Allowance by tax year start: £1,000 through 2026/27 (ends 5 April 2027), £3,000 from 2027/28.
TRADING_ALLOWANCE_INCREASE_START_YEAR = 2027
TRADING_ALLOWANCE_LEGACY_GBP = 1000.0
TRADING_ALLOWANCE_NEW_GBP = 3000.0


def _as_date(value: date | datetime) -> date:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value.date()
    return value


def tax_year_start_year(value: date | datetime) -> int:
    """Return the calendar year in which the UK tax year containing `value` started (6 April)."""
    d = _as_date(value)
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

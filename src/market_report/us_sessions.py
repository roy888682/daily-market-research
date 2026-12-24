"""Published regular-session dates for US cash equities, ETFs and futures."""
from datetime import date, timedelta

# NYSE Group calendar: https://www.nyse.com/trade/hours-calendars
# The Nasdaq 2026 equities dates are confirmed by Nasdaq Trader's calendar.
COVERED_YEARS = frozenset({2026, 2027, 2028})
US_EQUITY_EXCHANGES = frozenset({"ASE", "BTS", "NCM", "NGM", "NMS", "NYQ", "PCX"})
_CLOSED = frozenset(map(date.fromisoformat, """
2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25
2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25
2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31
2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24
2028-01-17 2028-02-21 2028-04-14 2028-05-29 2028-06-19
2028-07-04 2028-09-04 2028-11-23 2028-12-25
""".split()))
_EARLY_CLOSE = frozenset(map(date.fromisoformat,
    ("2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24")))


def is_session_day(day: date, us_calendar: bool) -> bool:
    return day.weekday() < 5 and (not us_calendar or day not in _CLOSED)


def previous_session_day(day: date, us_calendar: bool) -> date:
    day -= timedelta(days=1)
    while not is_session_day(day, us_calendar):
        day -= timedelta(days=1)
    return day


def published_close_hour(day: date) -> int | None:
    if day.year in COVERED_YEARS and is_session_day(day, True):
        return 13 if day in _EARLY_CLOSE else 16
    return None

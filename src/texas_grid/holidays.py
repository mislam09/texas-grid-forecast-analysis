"""US holidays that change demand in Texas, computed from their rules."""

from datetime import date, timedelta

_MONDAY, _THURSDAY = 0, 3
_JUNETEENTH_FEDERAL_SINCE = 2021


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (nth - 1))


def _last_monday_of_may(year: int) -> date:
    last = date(year, 5, 31)
    return last - timedelta(days=last.weekday())


def holidays(year: int) -> dict[date, str]:
    """Actual dates, not observed ones: load follows the day people stop working at home and at
    work, and a holiday that falls on a weekend already looks like one."""
    thanksgiving = _nth_weekday(year, 11, _THURSDAY, 4)
    days = {
        date(year, 1, 1): "New Year's Day",
        _nth_weekday(year, 1, _MONDAY, 3): "Martin Luther King Jr. Day",
        _nth_weekday(year, 2, _MONDAY, 3): "Presidents' Day",
        _last_monday_of_may(year): "Memorial Day",
        date(year, 7, 4): "Independence Day",
        _nth_weekday(year, 9, _MONDAY, 1): "Labor Day",
        thanksgiving: "Thanksgiving",
        thanksgiving + timedelta(days=1): "Day after Thanksgiving",
        date(year, 12, 24): "Christmas Eve",
        date(year, 12, 25): "Christmas Day",
        date(year, 12, 31): "New Year's Eve",
    }
    if year >= _JUNETEENTH_FEDERAL_SINCE:
        days[date(year, 6, 19)] = "Juneteenth"
    return days

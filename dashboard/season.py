"""Seasonal look (Christmas) for the dashboard and the sign-in page: ONE end date for both.

The dashboard build writes SEASON_END into the page, and the page shows the theme only while the viewer's
clock is on or before it. The sign-in server reads the same constant on every request. Past the date the
theme is off everywhere with no new deploy; if the date cannot be read or parsed, the theme stays off.
To run it again next year, set a new date here (and push main for the sign-in page)."""
from __future__ import annotations

import datetime as dt

SEASON_END = "2027-01-08T23:59:59.999+01:00"   # end of 8 January 2027, Nigeria time (WAT)


def season_end() -> dt.datetime | None:
    try:
        end = dt.datetime.fromisoformat(SEASON_END)
        return end if end.tzinfo else None        # a date without its time zone is not trusted: theme off
    except (TypeError, ValueError):
        return None


def season_on(now: dt.datetime | None = None) -> bool:
    end = season_end()
    if end is None:
        return False
    now = now or dt.datetime.now(dt.timezone.utc)
    return now <= end

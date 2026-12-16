"""The UTC day, in one place: its name, the instant it starts and the seconds until the next one starts.

Every daily allowance, quota and budget of the relay turns over at 00:00 UTC; each reads the day through here, so they turn over together.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta


def day_of(now: datetime | None = None) -> str:
    """The UTC day of `now` (today), as `YYYY-MM-DD`."""
    return (now or datetime.now(UTC)).strftime("%Y-%m-%d")


def midnight_iso(now: datetime | None = None) -> str:
    """The instant the UTC day of `now` (today) began, as an ISO time."""
    return (now or datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def seconds_to_next_day(now: datetime | None = None) -> int:
    """Seconds until the UTC day turns over (when the daily allowances reset), at least 1."""
    now = now or datetime.now(UTC)
    nxt = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return max(1, int((nxt - now).total_seconds()))

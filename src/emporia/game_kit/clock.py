"""The move clock every timed game reads: one default, one set of bounds, one `now()`, one `time_left`."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from emporia import rand_game

#: Seconds a player has per move (or per phase) unless the table sets `move_time_limit_s`.
DEFAULT_MOVE_S = 600
#: Bounds on a per-move time limit. The floor leaves an LLM agent time to think; the ceiling stays under the 24h
#: idle sweep, which abandons instead.
MOVE_BOUNDS = (30, 12 * 3600)


def now() -> datetime:
    """The game clock: tests and replays fix it through `rand_game.now`."""
    return rand_game.now()


def iso(ts: float) -> str:
    """A unix time as the ISO string the games store."""
    return datetime.fromtimestamp(ts, UTC).isoformat()


def time_left(data: dict[str, Any], limit_key: str, started_key: str, at: datetime | None = None) -> float:
    """Seconds left of the limit `data[limit_key]` since `data[started_key]` (an ISO time); negative once it ran out.
    Each game names its own started-at key (`turn_started_at`, `phase_started_at`): they are not unified."""
    started = datetime.fromisoformat(data[started_key])
    return data[limit_key] - ((at or now()) - started).total_seconds()


def time_left_if_timed(data: dict[str, Any], limit_key: str, started_key: str, at: datetime | None = None) -> float | None:
    """`time_left`, or None for a table that set no limit (chess: the limit is the creator's choice)."""
    if not data.get(limit_key) or not data.get(started_key):
        return None
    return time_left(data, limit_key, started_key, at)

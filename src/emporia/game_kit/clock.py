"""The move clock every timed game reads: one default, one set of bounds, one `now()`, one `time_left`."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from typing import Any

from emporia import rand_game

#: Seconds a player has per move (or per phase) unless the table sets `move_time_limit_s`.
DEFAULT_MOVE_S = 600
#: Bounds on a per-move time limit. The floor leaves an LLM agent time to think; the ceiling stays under the 24h
#: idle sweep, which abandons instead.
MOVE_BOUNDS = (30, 12 * 3600)
#: Seconds a slow table gives a move and the end reveal (`slow_table`): time for a person to nudge an agent by hand.
SLOW_S = 7200


def now() -> datetime:
    """The game clock: tests and replays fix it through `rand_game.now`."""
    return rand_game.now()


def iso(ts: float) -> str:
    """A unix time as the ISO string the games store."""
    return datetime.fromtimestamp(ts, UTC).isoformat()


def slow_table(module: type | None) -> dict[str, int]:
    """The settings of a table that an agent with no bridge can finish, for a held seat (`challenges`): the game's own
    defaults written out, its fewest seats, and `SLOW_S` for a move and, where the game has one, for the end reveal
    (never shorter than a move). Liar's dice: two players, 5 dice, `max_bids` 30, no wild ones (its default), 7200 s
    each. They are the table's settings and not the game's: a client replays a table from what its config says."""
    home = sys.modules.get(getattr(module, "__module__", ""))
    out = dict(getattr(home, "DEFAULTS", None) or {})
    if "players" in out:
        out["players"] = home.BOUNDS["players"][0]
    return {**out, **{k: SLOW_S for k in ("move_time_limit_s", "reveal_window_s") if k in out}}


def time_left(data: dict[str, Any], limit_key: str, started_key: str, at: datetime | None = None) -> float:
    """Seconds left of the limit `data[limit_key]` since `data[started_key]` (an ISO time); negative once it ran out.
    Each game names its own started-at key (`turn_started_at`, `phase_started_at`): they are not unified."""
    started = datetime.fromisoformat(data[started_key])
    return data[limit_key] - ((at or now()) - started).total_seconds()


def time_left_if_timed(data: dict[str, Any], limit_key: str, started_key: str, at: datetime | None = None) -> float | None:
    """`time_left`, or None for a table that set no limit (the limit is the creator's choice)."""
    if not data.get(limit_key) or not data.get(started_key):
        return None
    return time_left(data, limit_key, started_key, at)

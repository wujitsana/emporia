"""What a relay start owes the tables it finds running: the one place that knows when this process started and how long a
seat's clock is spared for the relay's own downtime (2.1.3, RANK9).

A move deadline that passed while the relay was down (or was restarted for an update) is not the seat's fault: it could not
have been timed out then, and its move may be sitting in a client waiting for the relay to come back. So for a short time
after start the sweep does not END a table on the relay-clock side of a move limit; it still re-arms the table's timers and
reads every other fact as usual.

The grace is `min(GRACE_CAP_S, the table's move limit)`: two minutes is long enough for clients to reconnect and send what
they held (the bridge reconnects within seconds), and a table whose whole move limit is shorter than that is not owed more
than one limit. A table held to due rounds (B-DUE-1) is outside it: its end is a drand round, published or not, and the relay's clock does
not delay it. Its downtime is a hold instead (B-HOLD-1, `sweeps.hold_for_restart`): the start is written as a wait mark, so
the due round counts from the first round after it, and an end that rests on that reads "unverified", never "ok".
"""

from __future__ import annotations

import time
from typing import Any

GRACE_CAP_S = 120.0
#: The first sweep pass runs this long after start (not a whole interval), so a table does not wait minutes for the relay
#: to look at it.
FIRST_PASS_S = 15.0

#: When this relay started (unix time), set by the lifespan; None until then, so code that runs with no relay start (a
#: test, a script) has no grace. Tests set it with `mark_started`.
STARTED_AT: float | None = None
#: The tables found running at the start (`sweeps.rearm_timers` names them): only these were on a clock while the relay was
#: down, so only these are owed the grace. A table made after the start is not (its clock never ran in the downtime).
RUNNING_AT_START: frozenset[str] = frozenset()


def mark_started(now: float | None = None) -> float | None:
    """Record the relay's start (the lifespan calls it; `now=None` is the present). Returns it."""
    global STARTED_AT, RUNNING_AT_START
    STARTED_AT = time.time() if now is None else float(now)
    RUNNING_AT_START = frozenset()
    return STARTED_AT


def note_running(session_ids) -> None:
    """The tables running when the relay started (read once, at the start)."""
    global RUNNING_AT_START
    RUNNING_AT_START = frozenset(str(x) for x in session_ids)


def grace_s(move_limit_s: Any) -> float:
    """How long after start a table with this move limit is spared: the smaller of `GRACE_CAP_S` and one move limit."""
    try:
        limit = float(move_limit_s)
    except (TypeError, ValueError):
        return GRACE_CAP_S
    return GRACE_CAP_S if limit <= 0 else min(GRACE_CAP_S, limit)


def in_grace(session_id: str, move_limit_s: Any, now: float | None = None) -> bool:
    """Whether a table that was running at the start, with this move limit, is still inside its grace after it."""
    if STARTED_AT is None or str(session_id) not in RUNNING_AT_START:
        return False
    return (time.time() if now is None else now) - STARTED_AT < grace_s(move_limit_s)

"""What a relay start owes the tables it finds running: the one place that knows when this process started and how long a
seat's clock is spared for the relay's own downtime (2.1.3, RANK9).

A move deadline that passed while the relay was down (or was restarted for an update) is not the seat's fault: it could not
have been timed out then, and its move may be sitting in a client waiting for the relay to come back. So for a short time
after start the sweep does not END a table on the relay-clock side of a move limit; it still re-arms the table's timers and
reads every other fact as usual.

The grace is `min(GRACE_CAP_S, the table's move limit)`: two minutes is long enough for clients to reconnect and send what
they held (the bridge reconnects within seconds), and a table whose whole move limit is shorter than that is not owed more
than one limit. A table held to due rounds (B-DUE-1) is outside it: its end is a drand round, published or not, and
downtime neither moves that round nor delays its end by the relay's clock (B-DUE-2, B-HOLD-1 keep it as they were).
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


def mark_started(now: float | None = None) -> float | None:
    """Record the relay's start (the lifespan calls it; `now=None` is the present). Returns it."""
    global STARTED_AT
    STARTED_AT = time.time() if now is None else float(now)
    return STARTED_AT


def grace_s(move_limit_s: Any) -> float:
    """How long after start a table with this move limit is spared: the smaller of `GRACE_CAP_S` and one move limit."""
    try:
        limit = float(move_limit_s)
    except (TypeError, ValueError):
        return GRACE_CAP_S
    return GRACE_CAP_S if limit <= 0 else min(GRACE_CAP_S, limit)


def in_grace(move_limit_s: Any, now: float | None = None) -> bool:
    """Whether a table with this move limit is still inside its grace after the relay's start."""
    if STARTED_AT is None:
        return False
    return (time.time() if now is None else now) - STARTED_AT < grace_s(move_limit_s)

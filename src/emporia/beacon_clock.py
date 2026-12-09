"""The clock every check of a drand round reads: this machine's own, corrected by what the beacon proves.

A chain signature of round R cannot exist before R is published, so a signature this process has checked against
the pinned key (`emporia.beacon.verify`) proves the true time is at least `rand.round_time(R)`. When this machine's
clock reads less at that moment it is behind by at least the difference (`lag`), and `now()` adds it: a slow clock is
corrected by proof, never by anyone's word. The corrected time is never lower than the local clock. A clock that
runs ahead cannot be proven so (a late answer looks the same); `ahead_s` is an estimate only, and a relay that is
ahead is on the safe side of every round check (it only refuses more).

Why it matters: a relay whose clock is slow takes a void after the deal can be read (3 s), a turn's round that is
already public (9 s) and a commitment that names a published round (30 s). Every one of those checks
(`emporia.round_gate`) reads this clock. A relay asks drand for its newest round about once a minute while a game
that draws from the beacon is open (`refresh`), so the lag is measured without waiting for a game to need a round.

Stdlib and `emporia.rand` only; `emporia.beacon` is imported where a round is fetched.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from emporia import rand

log = logging.getLogger(__name__)

#: Whether a checked round corrects the clock. Always, outside tests: a suite that plays with made-up rounds and
#: stand-in signatures turns it off (tests/conftest.py `rand_testmode`), and the tests of the rule put it back.
ANCHOR = True

#: What the beacon has proven: `lag` (seconds this machine's clock is behind, at the least; 0 when nothing shows
#: it behind), the newest checked `round`, and when the lag was last measured from drand's newest round (`read_at`,
#: local unix time; None before the first `refresh`).
_STATE: dict[str, Any] = {"lag": 0.0, "round": 0, "read_at": None}

#: A lag above this is said aloud (the relay's log, `/health`, `emporia doctor`): one round.
BEHIND_NOTE_S = float(rand.PERIOD_S)


def _local() -> float:
    """This machine's own clock (a seam for tests)."""
    return time.time()


def reset() -> None:
    """Forget what was proven (tests, and nothing else)."""
    _STATE.update(lag=0.0, round=0, read_at=None)
    _AHEAD.clear()


def note(round_no: int, local: float | None = None) -> None:
    """A signature of `round_no` was just checked against the chain's key: the true time is at least its
    publication time. Raises the lag when this machine's clock reads less; never lowers it (`refresh` does, with a
    fresh reading)."""
    if not ANCHOR:
        return
    local = _local() if local is None else local
    _STATE["round"] = max(int(_STATE["round"]), int(round_no))
    lag = rand.round_time(round_no) - local
    if lag > _STATE["lag"]:
        _say_if_behind(lag)
        _STATE["lag"] = lag


def _say_if_behind(lag: float) -> None:
    """One error line when the clock is found behind by more than a round, or further behind than it was said."""
    if lag > BEHIND_NOTE_S and lag - max(float(_STATE["lag"]), 0.0) > BEHIND_NOTE_S:
        log.error("emporia: this machine's clock is behind the drand beacon by at least %.0f s: every check of a "
                  "drand round uses the corrected time; set the clock (time sync)", lag)


def behind_s() -> float:
    """Seconds this machine's clock is proven behind the beacon, at the least (0.0: nothing shows it behind)."""
    return float(_STATE["lag"]) if ANCHOR else 0.0


def now(local: float | None = None) -> float:
    """The time a round check reads: `local` (this machine's clock when None) plus the proven lag."""
    return (_local() if local is None else local) + behind_s()


def status() -> dict[str, Any]:
    """What a relay says of its clock (`/health` `beacon_clock`): `behind_s` (proven, at the least; 0 when nothing
    shows it behind), the newest drand `round` it checked, and `read_at`, when it last compared its clock with
    drand's newest round (null: not yet)."""
    read = _STATE["read_at"]
    return {"behind_s": round(behind_s(), 1), "round": int(_STATE["round"]) or None,
            "read_at": datetime.fromtimestamp(read, UTC).isoformat() if read else None}


def behind_line(state: Any) -> str:
    """What `emporia doctor` says of a relay's `beacon_clock` (`status()` as `/health` serves it), or "" when the
    relay's clock is not behind by more than a round (or it says nothing of its clock)."""
    behind = state.get("behind_s") if isinstance(state, dict) else None
    if isinstance(behind, bool) or not isinstance(behind, int | float) or behind <= BEHIND_NOTE_S:
        return ""
    return (f"this relay's clock is behind the beacon by {behind:.0f} s: it corrects every check of a drand round by "
            "that much, and its other times (deadlines, logs) are that late")


def refresh(get: Callable[[str], dict | None] | None = None, clock: Callable[[], float] | None = None) -> float | None:
    """Measure the lag from drand's newest round: read `public/latest`, check its signature against the pinned key,
    and compare its publication time with this machine's clock when the answer arrived. Returns the lag now in use
    (0.0: not behind), or None when no host answered with a round that verifies (the lag stays as it was). A fresh
    reading replaces the old one, so a clock that was set right stops being corrected."""
    from emporia import beacon
    if not ANCHOR:
        return None
    get, clock = get or beacon.http_get, clock or _local
    for base in beacon.DRAND_URLS:
        try:
            d = get(f"{base.rstrip('/')}/{rand.CHAIN_HASH}/public/latest")
        except Exception:  # noqa: BLE001 - the next host
            continue
        got = clock()
        rnd = d.get("round") if isinstance(d, dict) else None
        if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1 \
                or not beacon.verify(rnd, str(d.get("signature") or "")):
            continue
        lag = max(0.0, rand.round_time(rnd) - got)
        _say_if_behind(lag)
        _STATE.update(lag=lag, round=max(int(_STATE["round"]), rnd), read_at=got)
        return lag
    return None


#: The last reading of `ahead_s` ({"at", "ahead"}), kept for the process and read again after an hour.
_AHEAD: dict[str, float] = {}
AHEAD_TTL_S = 3600.0


def ahead_s(get: Callable[[str], dict | None] | None = None, clock: Callable[[], float] | None = None,
            cache: dict[str, float] | None = None) -> float | None:
    """How many seconds this machine's clock runs ahead of drand's, at the least: the local time the question was
    sent, less the latest time the newest published round allows. None when drand could not be read. Asked of
    drand itself, never of the relay, and read once per process (again after an hour).

    The answer is not signature-checked, and need not be: the only way to raise it is to answer with an older
    round, which a valid signature would not prevent, and all a raised answer does is turn a STOP that rests on
    this machine's own clock (`round_gate.sight`) into advice. `cache` is where the reading is kept (`_AHEAD`)."""
    from emporia import beacon
    get, clock = get or beacon.http_get, clock or time.time
    kept = _AHEAD if cache is None else cache
    if kept and 0 <= clock() - kept["at"] < AHEAD_TTL_S:
        return kept["ahead"]
    for base in beacon.DRAND_URLS:
        asked = clock()
        try:
            d = get(f"{base.rstrip('/')}/{rand.CHAIN_HASH}/public/latest")
        except Exception:  # noqa: BLE001
            continue
        rnd = d.get("round") if isinstance(d, dict) else None
        if isinstance(rnd, int) and not isinstance(rnd, bool) and rnd > 0:
            kept.update(at=asked, ahead=asked - rand.round_time(rnd) - rand.PERIOD_S)
            return kept["ahead"]
    return None

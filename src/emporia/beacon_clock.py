"""The clock every check of a drand round reads: this machine's own, corrected by what the beacon proves.

A chain signature of round R cannot exist before R is published, so a signature this process has checked against
the pinned key (`emporia.beacon.verify`) proves the true time is at least `rand.round_time(R)` at the moment of the
check. When this machine's clock reads less it is behind (`behind_s`), and `now()` reads the proven time instead: a
slow clock is corrected by proof, never by anyone's word. The corrected time is never lower than the local clock.
A clock that runs ahead cannot be proven so (a late answer looks the same); `ahead_s` is an estimate only, and a
relay that is ahead is on the safe side of every round check (it only refuses more).

**A proof is kept against the monotonic clock, never as seconds to add to the wall clock.** The wall clock is the
thing in doubt: it is stepped (time sync, a person, a VM resumed), and a lag of 40 s measured before a step would
be added for ever to a clock that is now right, so honest rounds would read as named late (a STOP on a client, a
refusal on a relay). So each proof is stored as `round_time(R) - time.monotonic()`, a lower bound of (true time
less monotonic time), carried forward as `time.monotonic() + bound`, less what the monotonic clock may have gained
since (below): `floor()`, the earliest the true time can be now. `behind_s() = max(0, floor() - time.time())` is
worked out on every call. A wall clock stepped forward to the right time reads 0 behind at once; one stepped back
reads its new lag at once; no new reading is needed for either. Two proofs are kept, the one that proves the most
(`best`) and the newest (`fresh`), and `floor()` reads the higher of the two. A later proof never lowers what the
best one proves while it lasts, so a reading of drand's newest round that is a few seconds old cannot undo what a
fresher signature proved; and when the best one ages out the newest is there, so a relay that reads drand every
minute is never left with nothing.

Why monotonic keeps it a lower bound: `time.monotonic()` never goes back and is not stepped with the wall clock,
and where it stands still (on Linux it does not count time the machine is suspended) the floor only falls further
below the true time, which is the safe side. What it can do is run fast, so each second of a proof's age is
discounted by `DRIFT` (past its first `DRIFT_GRACE_S`), and a proof older than `PROOF_MAX_AGE_S` is dropped, not
kept with a discount that keeps growing: a relay reads drand again well before then (`refresh`), and a client
proves again with the next signature it checks.

Why it matters: a relay whose clock is slow takes a void after the deal can be read (3 s), a turn's round that is
already public (9 s) and a commitment that names a published round (30 s). Every one of those checks
(`emporia.round_gate`) reads this clock. A relay asks drand for its newest round about once a minute while a game
that draws from the beacon is open (`refresh`), so a slow clock is found without waiting for a game to need a round.

The state is this process's: a relay run as several workers proves, corrects and reports per worker.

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

#: What the beacon has proven: `best`, the proof that proves the most, and `fresh`, the newest one, each None before
#: any proof, else a pair (a lower bound of (true time - `time.monotonic()`), the monotonic time it was taken); the
#: newest checked `round`; when this clock was last compared with drand's newest round (`read_at`, local unix time;
#: None before the first `refresh`); and the lag last said in the log (`said`).
_STATE: dict[str, Any] = {"best": None, "fresh": None, "round": 0, "read_at": None, "compared": None, "said": 0.0}

#: How fast this machine's monotonic clock may run ahead of true time, as a fraction: 500 ppm (0.05 %). A proof is
#: carried forward by the monotonic clock, so a fast one would raise "now" past the truth: each second of a proof's
#: age is discounted by this much. Why 500 ppm: the quartz behind a computer's clock is made to within about 20 to
#: 100 ppm; `time.monotonic()` (CLOCK_MONOTONIC on Linux) has its rate corrected by time sync along with the wall
#: clock, which leaves a synced machine well under 1 ppm off; and 500 ppm is the largest rate error NTP corrects at
#: all, so a clock further off is broken, not drifting. Five times the worst quartz and hundreds of times a synced
#: machine; at most 0.57 s over a proof's whole life (`PROOF_MAX_AGE_S`), against round checks of 3 s and more.
DRIFT = 500e-6
#: A proof is trusted whole for its first minute, the time a relay with a beacon game open waits between two
#: readings of drand: at `DRIFT` that is at most 0.03 s, a hundredth of the narrowest round check (the 3 s void
#: cutoff). Each second past it is discounted, so the floor is never more than those 0.03 s above what `DRIFT`
#: alone allows.
DRIFT_GRACE_S = 60.0
#: A proof older than this is dropped. Twice the longest a relay waits between readings of drand (ten minutes, with
#: no beacon game open; a table created or started wakes it at once), so one reading that fails leaves no gap; a
#: client proves again with each signature it checks.
PROOF_MAX_AGE_S = 1200.0

#: A lag above this is said aloud (the relay's log, `/health`, `emporia doctor`): one round.
BEHIND_NOTE_S = float(rand.PERIOD_S)
#: A relay further behind than this plays no game with a draw per turn: a move's round is too early by the corrected
#: clock or too far ahead of the time the move is recorded with, whichever round is named (the round a client is
#: asked for, `CLIENT_TURN_LEAD_ROUNDS` ahead, does not fit under `MAX_TURN_LEAD_ROUNDS`). `round_gate` refuses
#: such a move naming the relay's clock (`clocks_apart`), and `emporia doctor` reports a failure, not a warning.
BEHIND_FAIL_S = float((rand.MAX_TURN_LEAD_ROUNDS - rand.CLIENT_TURN_LEAD_ROUNDS) * rand.PERIOD_S)


def _local() -> float:
    """This machine's own clock (a seam for tests)."""
    return time.time()


def _mono() -> float:
    """This machine's monotonic clock, which every proof is kept against (a seam for tests)."""
    return time.monotonic()


def reset() -> None:
    """Forget what was proven (tests, and nothing else)."""
    _STATE.update(best=None, fresh=None, round=0, read_at=None, compared=None, said=0.0)
    _AHEAD.clear()


def _carried(proof: tuple[float, float] | None, at: float) -> float | None:
    """What `proof` (bound, taken) proves of the true time at monotonic time `at`: its bound carried forward, less
    `DRIFT` for each second of its age past `DRIFT_GRACE_S`. None for no proof, or one older than
    `PROOF_MAX_AGE_S`."""
    if proof is None:
        return None
    bound, taken = proof
    age = at - taken
    if age > PROOF_MAX_AGE_S:
        return None
    return at + bound - DRIFT * max(0.0, age - DRIFT_GRACE_S)


def note(round_no: int, mono: float | None = None) -> None:
    """A signature of `round_no` was just checked against the chain's key (at monotonic time `mono`; now when
    None): the true time was at least its publication time then. Kept as the newest proof, and as the best one
    when it proves more now than the best one does."""
    if not ANCHOR:
        return
    _STATE["round"] = max(int(_STATE["round"]), int(round_no))
    at = _mono()
    taken = at if mono is None else float(mono)
    proof = (rand.round_time(round_no) - taken, taken)
    proves = _carried(proof, at)
    if proves is None:
        return
    fresh = _STATE["fresh"]
    if _carried(fresh, at) is None or taken >= fresh[1]:
        _STATE["fresh"] = proof
    if (held := _carried(_STATE["best"], at)) is None or proves > held:
        _STATE["best"] = proof
        _say_if_behind(behind_s())


def _say_if_behind(lag: float) -> None:
    """One error line when the clock is found behind by more than a round, or a round further behind than it was
    last said; a clock found right again is forgotten, so a later lag is said anew."""
    if lag <= BEHIND_NOTE_S:
        _STATE["said"] = 0.0
    elif lag - float(_STATE["said"]) > BEHIND_NOTE_S:
        _STATE["said"] = lag
        log.error("emporia: this machine's clock is behind the drand beacon by at least %.0f s: every check of a "
                  "drand round uses the corrected time; set the clock (time sync)", lag)


def floor() -> float | None:
    """The earliest the true time can be now, by what the beacon proved (None: nothing proven, every proof too old,
    or the correction is off): the best and the newest proof, each carried forward by the monotonic clock less what
    it may have gained (`_carried`), whichever proves more."""
    if not ANCHOR:
        return None
    at = _mono()
    held = [p for p in (_carried(_STATE["best"], at), _carried(_STATE["fresh"], at)) if p is not None]
    return max(held) if held else None


def behind_s() -> float:
    """Seconds this machine's clock is behind the beacon right now, at the least (0.0: nothing shows it behind).
    Worked out on every call from the proof and both clocks, so a clock that was set right reads 0.0 at once."""
    proven = floor()
    return 0.0 if proven is None else max(0.0, proven - _local())


def now(local: float | None = None) -> float:
    """The time a round check reads: `local` (this machine's clock when None), or the time the beacon proves when
    that is later. Never lower than `local`."""
    local = _local() if local is None else local
    proven = floor()
    return local if proven is None else max(local, proven)


#: `proven_now` reads a proof this near the clock as the clock's own time (the arithmetic of carrying a proof forward
#: must not put a round that was just checked a hair before its own publication).
PROVEN_SLACK_S = 0.001


def proven_now(local: float | None = None, get: Callable[[str], dict | None] | None = None) -> float:
    """The time a decision that lets a SECRET leave reads (a move not made in time, a deadline round that passed):
    `local` (this machine's clock when None), and no later than what a checked drand signature proves (`floor`). `now`
    corrects a clock that is slow; this is the other direction: a clock that runs ahead reads a deadline as passed
    before it has, the secret leaves, an honest relay refuses it, and the seat has given its secret away and plays
    no further move (audit 12-22). A round's signature cannot be made before the round is published, so by this time
    a round is published only when this machine checked a signature of it or of a later one.

    A proof that reaches the round the clock is in is used as it is; otherwise drand's newest round is read and checked first
    (`refresh`: one request, one signature). When drand cannot be read at all the clock's own time stands, as before:
    a machine with no way to drand must still be able to reveal, and it is the fast clock AND no drand together that
    is left."""
    local = _local() if local is None else local
    if not ANCHOR:
        return local
    proven = floor()
    if proven is None or rand.round_at(proven + PROVEN_SLACK_S) < rand.round_at(local):
        if refresh(get) is None:
            return local
        proven = floor()
    return local if proven is None else min(local, proven + PROVEN_SLACK_S)


def status() -> dict[str, Any]:
    """What a relay says of its clock (`/health` `beacon_clock`): `behind_s` (proven, at the least; 0 when nothing
    shows it behind), the newest drand `round` it checked, and `read_at`, when it last compared its clock with
    drand's newest round (null: not yet)."""
    read = _STATE["read_at"]
    return {"behind_s": round(behind_s(), 1), "round": int(_STATE["round"]) or None,
            "read_at": datetime.fromtimestamp(read, UTC).isoformat() if read else None}


def read_at() -> float | None:
    """When this clock was last compared with drand's newest round (local unix time), or None before the first
    reading that answered."""
    return _STATE["read_at"]


def behind_line(state: Any) -> str:
    """What `emporia doctor` says of a relay's `beacon_clock` (`status()` as `/health` serves it), or "" when the
    relay's clock is not behind by more than a round (or it says nothing of its clock)."""
    behind = state.get("behind_s") if isinstance(state, dict) else None
    if isinstance(behind, bool) or not isinstance(behind, int | float) or behind <= BEHIND_NOTE_S:
        return ""
    return (f"this relay's clock is behind the beacon by {behind:.0f} s: it corrects every check of a drand round by "
            "that much, and its other times (deadlines, logs) are that late")


def too_far_behind(state: Any) -> bool:
    """Whether a relay's `beacon_clock` (as `/health` serves it) shows a clock too far behind for a game with a draw
    per turn to be played there (`BEHIND_FAIL_S`)."""
    behind = state.get("behind_s") if isinstance(state, dict) else None
    return not isinstance(behind, bool) and isinstance(behind, int | float) and behind > BEHIND_FAIL_S


def refresh(get: Callable[[str], dict | None] | None = None, mono: Callable[[], float] | None = None) -> float | None:
    """Compare this clock with drand's newest round: read `public/latest`, check its signature against the pinned
    key, and keep it as one more proof, taken at the moment the answer arrived (`note`). Returns the seconds this
    clock is behind now (0.0: not behind), or None when no host answered with a round that verifies. A reading only
    ever adds a proof: the newest round is up to a period old when it is read (older behind a cache), so it must
    not replace what a fresher signature proved; and a clock that was set right needs no reading to stop being
    corrected (`behind_s`)."""
    from emporia import beacon
    if not ANCHOR:
        return None
    get, mono = get or beacon.http_get, mono or _mono
    for base in beacon.DRAND_URLS:
        try:
            d = get(f"{base.rstrip('/')}/{rand.CHAIN_HASH}/public/latest")
        except Exception:  # noqa: BLE001 - the next host
            continue
        got = mono()
        rnd = d.get("round") if isinstance(d, dict) else None
        if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1 \
                or not beacon.verify(rnd, str(d.get("signature") or "")):
            continue
        note(rnd, got)
        _STATE["read_at"], _STATE["compared"] = _local(), _mono()
        return behind_s()
    return None


#: The last reading of `ahead_s` ({"at", "ahead"}), kept for the process and read again after an hour.
#: A client compares its clock with drand before it names a commitment's round unless a proof is newer than this.
COMPARED_MAX_AGE_S = 60.0


def compared(get: Callable[[str], dict | None] | None = None) -> None:
    """Before a client names a round for a commitment: make sure this clock was compared with drand within the last
    `COMPARED_MAX_AGE_S` (`refresh`; a signature checked meanwhile does not count: it may be an old round's). A process that had checked no signature yet named its
    round by the bare local clock: a machine a minute slow had every create and join refused as too early, and one
    half a minute slow named a round too near as the last joiner (audit 12-22). Never raises; drand out of reach
    leaves the clock as it was."""
    last = _STATE["compared"]
    if ANCHOR and (last is None or _mono() - last > COMPARED_MAX_AGE_S):
        try:
            refresh(get)
        except Exception:  # noqa: BLE001 - a comparison that fails changes nothing
            pass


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
    get, clock = get or beacon.http_get, clock or _local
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

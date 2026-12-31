"""`GET /beacon/{round}`: a cache of drand's public rounds for the randomness service
(`emporia:rand:v1`, architecture-v2 section 5.1).

The relay is a courtesy here, not a trust point: it only returns a round whose BLS signature it
has verified against the pinned chain key, and every client verifies the signature again itself.
A relay that served a wrong value, or none, is caught at once, or simply bypassed (a client
falls back to drand's own servers).
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from starlette.concurrency import run_in_threadpool

from emporia import beacon, beacon_clock, rand, round_gate
from emporia import relay_state

router = APIRouter()

#: Beacon reads the relay makes for clients (not for its own game checks) per round are cached.
_FETCH = beacon.http_get      # a seam: tests replace it with recorded beacons


def cached(round_no: int) -> str | None:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT signature FROM beacon_rounds WHERE round = ?", (round_no,)).fetchone()
    return row["signature"] if row else None


def stored(rounds: list[int]) -> dict[int, str]:
    """The signatures this relay holds of `rounds`, in one read."""
    if not rounds:
        return {}
    want = set(rounds)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT round, signature FROM beacon_rounds WHERE round BETWEEN ? AND ?",
                            (min(want), max(want))).fetchall()
    return {r["round"]: r["signature"] for r in rows if r["round"] in want and r["signature"]}


def seen_at(round_no: int) -> str | None:
    """When this relay first stored the round (the time on its cache row), or None while it holds none. What the
    relay observed, apart from when the beacon's own cadence expects the round; a view's fact, never a game's."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT fetched_at FROM beacon_rounds WHERE round = ?", (round_no,)).fetchone()
    return (row["fetched_at"] or None) if row else None


def with_seen_at(view: dict[str, Any]) -> dict[str, Any]:
    """`view` (what a game's `derived` shows) with `seen_at` on the `draw` it names, at the top or on its `board`: the
    relay's own observation of that round, added where the view is served and nowhere else."""
    for holder in (view, view.get("board")):
        draw = holder.get("draw") if isinstance(holder, dict) else None
        if isinstance(draw, dict) and draw.get("round"):
            try:
                draw["seen_at"] = seen_at(int(draw["round"]))
            except Exception:  # noqa: BLE001 — a view only: the draw is served without the observation
                draw["seen_at"] = None
    return view


#: A round drand could not give is not asked for again for this long: during an outage every caller would otherwise
#: pay the full timeout of every host, again and again.
MISS_TTL_S = 60.0
#: A round this young (seconds since its publication time) may simply not be at drand's servers yet; its miss is
#: remembered only briefly, or one request at the publication instant would block the round for a minute.
FRESH_ROUND_S = 10.0
FRESH_MISS_TTL_S = 2.0
_MISS: dict[int, float] = {}
#: One lookup of a round at a time: everything that waits for a round (a table's timers, many tables) wakes at its
#: publication, and each would otherwise fetch it and check its signature. Shared by rounds that differ by a multiple.
_LOOKUP_LOCKS = tuple(threading.Lock() for _ in range(32))


def miss_ttl(round_no: int, now: float) -> float:
    """How long a failed lookup is remembered: a round that has been out of reach for long is asked for less often
    (a minute, then five, then fifteen), so a long outage costs a few lookups an hour, not a few hundred."""
    age = now - rand.round_time(round_no)
    if age < FRESH_ROUND_S:
        return FRESH_MISS_TTL_S
    return MISS_TTL_S if age < 600 else 300.0 if age < 3600 else 900.0


def signature(round_no: int) -> str | None:
    """The verified signature of a round that has been published, from the cache or drand; else None. A failed
    lookup is remembered for `MISS_TTL_S`; a caller that gets None waits and asks again later."""
    if not beacon.available(round_no, beacon_clock.now()):
        return None
    if sig := cached(round_no):
        return sig
    with _LOOKUP_LOCKS[round_no % len(_LOOKUP_LOCKS)]:
        return cached(round_no) or _look_up(round_no)      # another caller may have stored it meanwhile


def _look_up(round_no: int) -> str | None:
    """Ask drand for a published round, unless it was missed a moment ago; keep it, or the miss."""
    if (t := _MISS.get(round_no)) is not None and time.monotonic() - t < miss_ttl(round_no, time.time()):
        return None
    sig = beacon.fetch(round_no, _FETCH)
    if not sig:
        if len(_MISS) > 4096:
            _MISS.clear()
        _MISS[round_no] = time.monotonic()
    else:
        _MISS.pop(round_no, None)
    if sig:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO beacon_rounds (round, signature, fetched_at) VALUES (?, ?, ?)",
                         (round_no, sig, datetime.now(UTC).isoformat()))
    return sig


#: A round the relay will look up for an anonymous reader, if it has not stored it: one this recent (rounds
#: it holds for its own games are stored when it checks them, and are served whatever their age).
RECENT_ROUNDS = 200          # 10 minutes of 3 s rounds
#: Uncached lookups (drand fetches plus a BLS check) the route makes for readers, relay-wide, per minute.
LOOKUPS_PER_MINUTE = 20
_lookups: list[float] = []


def _lookup_budget(now: float) -> bool:
    _lookups[:] = [t for t in _lookups if now - t < 60]
    if len(_lookups) >= LOOKUPS_PER_MINUTE:
        return False
    _lookups.append(now)
    return True


@router.get("/beacon/{round_no}")
async def get_beacon(round_no: int) -> dict[str, Any]:
    if round_no < 1:
        raise HTTPException(400, "a drand round is a whole number from 1")
    if not beacon.available(round_no):
        raise HTTPException(404, {"error": "round not published yet",
                                  "round": round_no, "available_at": rand.round_time(round_no)})
    sig = await run_in_threadpool(cached, round_no)
    if not sig:
        now = time.time()
        if round_gate.older_than(round_no, RECENT_ROUNDS, now):
            raise HTTPException(404, {"error": "this relay holds only recent rounds and the ones its games used; "
                                               "ask drand directly", "round": round_no})
        if not _lookup_budget(now):
            raise HTTPException(429, "this relay is looking up rounds as fast as it allows; ask drand directly "
                                     "or retry shortly")
        sig = await run_in_threadpool(lambda: signature(round_no))     # looked up at call time
    if not sig:
        raise HTTPException(502, "this relay could not read that round from drand; ask drand directly")
    return {"round": round_no, "signature": sig, "chain": rand.CHAIN_HASH, "scheme": rand.SCHEME}

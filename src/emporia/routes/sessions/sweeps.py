"""The sweeps: expired service deadlines, challenges nobody took, idle games. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

from starlette.concurrency import run_in_threadpool

from emporia import beacon, rand_game
from emporia import relay_server as rs
from emporia import attempt_store
from emporia.beacon_game import needed_round
from emporia.module_sdk import (
    MODULE_REGISTRY,
    SessionState,
    get_interaction_module,
)
from emporia.routes import beacon as beacon_route


async def _round_out(module, state: SessionState) -> int | None:
    """The drand round `state` cannot go on without (`beacon_game.needed_round`: every game's, read from its
    declaration in one place) while this relay cannot read it: not published yet, or published and out of its reach.
    None once it is read, or when the game waits on no round. `state` carries the rounds already read
    (`_with_beacon`)."""
    rnd = needed_round(module, state)
    if not rnd or await run_in_threadpool(beacon_route.signature, int(rnd)):
        return None
    return int(rnd)


def _hold_for_beacon(module, s: dict, state: SessionState, rnd: int, now_ts: float) -> SessionState:
    """A round the game cannot go on without (`rnd`) is published but the relay cannot read it (drand or the network
    is down): note the wait in the stored game and start the players' move clock no earlier, so nobody is timed out
    for the relay's wait. The sweep asks again next time; the game ends only if the round stays lost
    (`rand_game.BEACON_GIVE_UP_S`). The mark goes in `metadata` for a game whose verification replays its signed log
    (`REPLAY_WITH_RAND`, and a game with no commitments: dealt Blotto), so its `data` takes no new key; a game with
    commitments that is not replayed keeps it in `data`, where Tesseract's clock reads it (`rand_game.wait_mark`)."""
    key = None if module.HAS_CLOCK_PHASE else next((k for k in ("turn_started_at", "phase_started_at") if state.data.get(k)), None)
    in_meta = bool(getattr(module, "REPLAY_WITH_RAND", False)) or not getattr(module, "USES_RAND", False)
    data, meta = rand_game.note_wait(s["state"]["data"], s["state"].get("metadata") or {}, rnd, now_ts, key, in_meta)
    stored = {**s["state"], "data": data, "metadata": meta}
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ? AND step_number = ? AND status = 'active'",
                     (json.dumps(attempt_store.carried(conn, s["session_id"], stored)), s["session_id"],
                      s["step_number"]))
    data, meta = rand_game.note_wait(state.data, state.metadata, rnd, now_ts, key, in_meta)
    return SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number, metadata=meta)


#: What `_end_on_time` did with one table.
ENDED, GOES_ON, SKIPPED = "ended", "", "skipped"


async def _end_on_time(module, s: dict) -> str:
    """One active table as the deadline sweep reads it: the rounds it needs read in (`_with_beacon`); a hold while a
    round it cannot go on without is published and out of the relay's reach (`_hold_for_beacon`, for every game that
    declares its draws); then its end, when its rules say it is over, or when that round stays lost for good (the
    stated void, `rand_game.beacon_lost_outcome`, whatever the game's own rules would wait for). `ENDED`, `GOES_ON`
    or `SKIPPED` (a session it could not read). A table waiting on a late round runs this the moment the round lands
    (`clocks._end_when_read`); the sweep is that timer's lazy twin, since a restart loses timers."""
    try:
        state = SessionState.from_dict(s["state"])
        state = await _with_beacon(module, s["session_id"], state)   # a result on time needs the round
        now_ts = rand_game.now().timestamp()
        rnd = await _round_out(module, state)
        held = bool(rnd) and beacon.available(rnd, rand_game.beacon_now(now_ts))
        if held:
            state = _hold_for_beacon(module, s, state, rnd, now_ts)    # unread: wait, the clocks stand still
        is_over, outcome = module.is_terminal(state)
        lost = held and not is_over and rand_game.beacon_lost(rnd, now_ts)
        if lost:
            is_over, outcome = True, rand_game.beacon_lost_outcome(rnd)
    except Exception as e:  # noqa: BLE001 — one unreadable session must not stop the sweep
        # gamify-all review: the first timed session the sweep could not read raised out
        # of it, so no later session (of this game or any after it) was ever ended on time.
        rs.logger.warning("deadline_sweep_skipped_session",
                          extra={"session_id": s.get("session_id"), "module_type": s.get("module_type"),
                                 "error": f"{type(e).__name__}: {e}"})
        return SKIPPED
    if not is_over:
        if module.HAS_CLOCK_PHASE:
            # a timer lost to a restart: announce what the clock opened, and watch the next deadline
            await _announce_clock_phase(s["session_id"])
            if s["session_id"] not in _CLOCK_WATCH:
                try:
                    _watch_clock(s["session_id"])
                except Exception:  # noqa: BLE001 — the next sweep tries again
                    pass
        return GOES_ON
    # The awaits above (a beacon fetch) let a move land: the end was computed on the state read before them.
    now_row = rs.load_session(s["session_id"])
    if not now_row or now_row["status"] != "active" or now_row["step_number"] != s["step_number"]:
        return GOES_ON
    # Claimed like a fund, so a racing submit_action and this sweep
    # cannot both settle the same session.
    if not rs.claim_session_status(s["session_id"], "active", "completed"):
        return GOES_ON
    if module.USES_RAND or lost:     # one end: the round the clock's result came from, the result, no pending seat
        s = {**s, "state": _store_clock_end(s["session_id"], state, outcome)}
    await _finish_session(s["session_id"], s, module, outcome)
    return ENDED


async def sweep_service_deadlines(limit: int = 200) -> dict[str, int]:
    """End service sessions whose deadline passed with nobody acting (P112).

    The service module's timeouts (refund if never delivered, auto-confirm for
    the seller once delivered and the buyer's window lapsed) were evaluated only
    inside submit_action. A buyer who went silent after delivery was therefore
    never auto-confirmed: nothing captured the hold, and it lapsed back to them
    with the seller unpaid. Run by the relay's payout reconcile loop.
    """
    counts = {"service_timeouts": 0, "game_timeouts": 0}
    # P131: every module whose clock can end it (TIMED) — a game with a
    # move limit too, not only service deadlines.
    for module_type in sorted(MODULE_REGISTRY):
        module = get_interaction_module(module_type)
        if not module.TIMED:
            continue
        key = "service_timeouts" if module_type == SERVICE_MODULE else "game_timeouts"
        for s in rs.active_sessions_of(module_type, limit):
            done = await _end_on_time(module, s)
            if done == SKIPPED:
                counts["skipped"] = counts.get("skipped", 0) + 1
            elif done == ENDED:
                counts[key] += 1
    counts["challenges_expired"] = await _sweep_expired_challenges(limit)
    return counts


async def _sweep_expired_challenges(limit: int) -> int:
    """quests:v4: end challenges nobody took before they expired — unstarted, so no fault, holds released."""
    from emporia import challenges as C
    with rs.DB_LOCK, rs.get_db() as conn:
        rows = conn.execute("SELECT * FROM sessions WHERE status = 'waiting' AND config_json LIKE '%\"challenge\"%' "
                            "ORDER BY created_at LIMIT ?", (limit,)).fetchall()
    n = 0
    for r in rows:
        try:
            s = rs._session_row_to_dict(r)
        except ValueError:
            continue
        if C.expired(ch := C.of(s)) and await _abandon(s, reason=f"challenge expired at {ch['expires_at']}") is not None:
            n += 1
    return n


async def end_priced_deals(agent_id: str | None = None) -> int:
    """A deal stored with a price (made before priced deals ended) can no longer be started or funded: end each
    one still waiting or awaiting funding through the normal abandon path. Rows only change status, none is deleted,
    and a second run finds nothing. With `agent_id`, only that agent's deals (so leaving the relay is never blocked)."""
    from emporia.deal_price import is_priced
    sql = ("SELECT s.* FROM sessions s WHERE s.module_type = ? AND s.status IN ('waiting', 'awaiting_funding')")
    args: tuple = (SERVICE_MODULE,)
    if agent_id:
        sql += " AND s.session_id IN (SELECT session_id FROM participants WHERE agent_id = ?)"
        args += (agent_id,)
    with rs.DB_LOCK, rs.get_db() as conn:
        rows = conn.execute(sql + " ORDER BY s.created_at", args).fetchall()
    n = 0
    for r in rows:
        try:
            s = rs._session_row_to_dict(r)
        except ValueError:
            continue
        if is_priced(s.get("payment_rules") or {}) and await _abandon(s, reason="this relay does not take priced deals") is not None:
            n += 1
            rs.logger.info("priced_deal_ended", extra={"session_id": s["session_id"]})
    return n


def _idle_hours() -> float:
    try:
        return float(os.environ.get("EMPORIA_SESSION_IDLE_HOURS", "24"))
    except ValueError:
        return 24.0


async def sweep_idle_sessions(limit: int = 200) -> dict[str, int]:
    """Abandon sessions nobody has acted in for EMPORIA_SESSION_IDLE_HOURS
    (default 24; 0 turns it off, and then only an unfinished game of a type this relay does not offer still ends),
    releasing any hold (P129).

    A game whose player stopped answering (in testing: the agent's model
    budget ran out mid-game) stayed `active` for good, and the one who could
    still move could not end it. Abandoned, not forfeited: an idle player may
    be a broken one. Service sessions keep their own
    deadlines (sweep_service_deadlines).
    """
    counts = {"idle_abandoned": 0}
    hours = _idle_hours()
    if hours <= 0:
        counts["idle_abandoned"] += await _end_unoffered_games(limit)    # the idle sweep off: these still end
        return counts
    before = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    for s in rs.idle_sessions(before, SERVICE_MODULE, limit):
        if await _abandon(s, reason=f"no action for {hours:g}h") is not None:
            counts["idle_abandoned"] += 1
    return counts


async def _end_unoffered_games(limit: int) -> int:
    """Abandon each unfinished session of an `emporia:` game this relay does not offer: no move on it is accepted, so
    nothing can finish it. It goes through `_abandon` like any ended game (a status change, never a delete), so
    a members-only game with posts keeps its row, which is what holds those posts closed to others."""
    from emporia.session_rows import PRUNABLE_PREFIX
    with rs.DB_LOCK, rs.get_db() as conn:
        rows = conn.execute("SELECT * FROM sessions WHERE status IN ('waiting', 'active', 'awaiting_funding') "
                            "AND module_type LIKE ? ORDER BY updated_at", (PRUNABLE_PREFIX + "%",)).fetchall()
    n = 0
    for r in rows:
        if r["module_type"] in MODULE_REGISTRY:
            continue
        if n >= limit:
            break
        try:
            s = rs._session_row_to_dict(r)
        except ValueError:
            continue
        if await _abandon(s, reason="this relay does not offer this game") is not None:
            n += 1
    return n


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.clocks import _CLOCK_WATCH, _announce_clock_phase, _watch_clock
from emporia.routes.sessions.constants import SERVICE_MODULE
from emporia.routes.sessions.finish import _abandon, _finish_session, _store_clock_end
from emporia.routes.sessions.rand_commits import _with_beacon

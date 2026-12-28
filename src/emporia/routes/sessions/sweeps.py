"""The sweeps: expired service deadlines, challenges nobody took, idle games. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from starlette.concurrency import run_in_threadpool

from emporia import beacon, due_rounds, rand, rand_game, restart_grace, round_gate
from emporia import relay_server as rs
from emporia import attempt_store
from emporia.beacon_game import needed_round
from emporia.module_sdk import (
    MODULE_REGISTRY,
    SessionState,
    get_interaction_module,
)
from emporia.routes import beacon as beacon_route
from emporia import relay_state


async def _round_out(module, state: SessionState, *, relay_only: bool = False) -> int | None:
    """The drand round `state` cannot go on without (`beacon_game.needed_round`: every game's, read from its
    declaration in one place) while this relay cannot read it: not published yet, or published and out of its reach.
    None once it is read, or when the game waits on no round. `state` carries the rounds already read
    (`_with_beacon`). `relay_only`: only a round the relay itself needs to go on (`needed_round`)."""
    rnd = needed_round(module, state, relay_only=relay_only)
    if not rnd or await run_in_threadpool(beacon_route.signature, int(rnd)):
        return None
    return int(rnd)


def stored_now(conn: Any, session_id: str, step: int) -> dict[str, Any] | None:
    """The stored state of an active table still at `step`, as the row holds it now (the caller holds the database lock);
    None when the table moved on or is over: a write that rests on the snapshot it read then writes nothing."""
    row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ? AND step_number = ? AND status = 'active'",
                       (session_id, step)).fetchone()
    try:
        state = json.loads(row[0]) if row else None
    except ValueError:
        return None
    return state if isinstance(state, dict) and isinstance(state.get("data"), dict) else None


def _hold_for_beacon(module, s: dict, state: SessionState, rnd: int, now_ts: float, *, clocks: bool = True) -> SessionState:
    """A round the game cannot go on without (`rnd`) is published but the relay cannot read it (drand or the network
    is down): note the wait in the stored game and start the players' move clock no earlier, so nobody is timed out
    for the relay's wait. The sweep asks again next time; the game ends only if the round stays lost and the table
    stays still (`_still_for`). Relay facts go in `metadata`, in every game (B-HOLD-2): the wait mark
    (`rand_game.note_wait`) and the hold (`_hold_record`). A game whose own clock reads the mark (Tesseract's phases)
    reads it from the metadata (`rand_game.ruled`, `rand_game.wait_mark`), and no draw reads it. `clocks=False`: record only
    the hold (for the give-up), start no clock and leave no mark (a due round that cannot be read: nobody gets a new limit)."""
    key = None if module.HAS_CLOCK_PHASE else next((k for k in ("turn_started_at", "phase_started_at") if state.data.get(k)), None)

    def noted(data: dict, meta: dict) -> tuple[dict, dict]:
        if clocks:
            data, meta = rand_game.note_wait(data, meta, rnd, now_ts, key)
        return data, {**meta, HOLD_KEY: _hold_record(meta.get(HOLD_KEY), rnd, state.step_number, now_ts)}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        # Read and written in one go from the row as it is now: the awaits before this (a beacon fetch) let a round proof, a
        # closed-table confirmation or a leave land in the metadata without a new step, and a write from the snapshot
        # taken before them would put them away (review S9).
        fresh = stored_now(conn, s["session_id"], s["step_number"])
        if fresh is not None:
            data, meta = noted(fresh["data"], fresh.get("metadata") or {})
            conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ? AND step_number = ? AND status = 'active'",
                         (json.dumps(attempt_store.carried(conn, s["session_id"], {**fresh, "data": data, "metadata": meta})),
                          s["session_id"], s["step_number"]))
    data, meta = noted(state.data, state.metadata)
    return SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number, metadata=meta)


#: Where the hold on an unread round is kept (`metadata`): `{"round", "step", "since"}`.
HOLD_KEY = "beacon_hold"


def _hold_record(prev: Any, rnd: int, step: int, now_ts: float) -> dict[str, Any]:
    """The hold on `rnd` at the table's `step`: since when the table has stood still while the round is out of reach.
    A new hold counts from the round's publication; a move landed since the last look (`step` moved) starts it again
    now, so a table that is still being played is never voided for a round the relay needs only to settle."""
    if isinstance(prev, dict) and prev.get("round") == rnd:
        if prev.get("step") == step and isinstance(prev.get("since"), int | float):
            return prev
        return {"round": rnd, "step": step, "since": now_ts}
    return {"round": rnd, "step": step, "since": rand.round_time(rnd)}


def _still_for(state: SessionState, now_ts: float) -> float:
    """How long the table has stood still with its round out of reach (`_hold_record`), in seconds; 0 when not held."""
    hold = state.metadata.get(HOLD_KEY)
    return now_ts - float(hold["since"]) if isinstance(hold, dict) and hold.get("since") is not None else 0.0


#: What `_end_on_time` did with one table.
ENDED, GOES_ON, SKIPPED = "ended", "", "skipped"


#: Tables already told that their reveals are owed after a move clock ran out (a game that holds the clock's end open for
#: the reveals, `AUTO_REVEAL`: Spillway v2). Once per table and process: the reminder covers a seat that missed it.
_REVEAL_TOLD: set[str] = set()


async def _tell_reveals_due(module, s: dict, state: SessionState) -> None:
    """A game whose move clock ran out waits for each seat's reveal (no move lands to tell them): the sweep sends the
    `your_turn` "reveal" frame once, with the deadline, to every seat that has not revealed."""
    sid = s["session_id"]
    if not getattr(module, "AUTO_REVEAL", False) or sid in _REVEAL_TOLD or not module.reveal_due(rand_game.ruled(state.data, state.metadata)) \
            or state.data.get("ended"):
        return
    _REVEAL_TOLD.add(sid)
    if len(_REVEAL_TOLD) > 2000:
        _REVEAL_TOLD.clear()
    from emporia.routes.session_notify import turn_notice
    data = state.data
    left = data["move_time_limit_s"] + int(data.get("reveal_window_s") or 0) \
        - (rand_game.now() - datetime.fromisoformat(data["turn_started_at"])).total_seconds()
    by = (rand_game.now() + timedelta(seconds=max(left, 0))).isoformat()
    revealed = (data.get("rand") or {}).get("reveals") or {}
    for p in s["participants"]:
        if p not in revealed:
            await rs.broadcast_to_agent(p, turn_notice(sid, s, step=int(s.get("step_number") or 0), reason="reminder",
                                                       extra={"reveal": True, "reveal_by": by}))


def _log_skipped(s: dict, e: Exception) -> None:
    relay_state.logger.warning("deadline_sweep_skipped_session",
                               extra={"session_id": s.get("session_id"), "module_type": s.get("module_type"),
                                      "error": f"{type(e).__name__}: {e}"})


async def _end_on_time(module, s: dict) -> str:
    """One active table as the deadline sweep reads it: the rounds it needs read in (`_with_beacon`); a hold while a
    round it cannot go on without is published and out of the relay's reach (`_hold_for_beacon`, for every game that
    declares its draws); then its end, when its rules say it is over, or when that round stays lost for good (the
    stated void, `rand_game.beacon_lost_outcome`, whatever the game's own rules would wait for). `ENDED`, `GOES_ON`
    or `SKIPPED` (a session it could not read). A Tesseract table waiting on a late round runs this the moment the
    round lands (`clocks._end_when_read`, started with its clock timer); for every game the sweep is the lazy twin,
    and the only look for a game with no clock timer."""
    try:
        from emporia.routes.sessions.owed import owes_line      # here: loaded first, it would change the routes' order
        if owes_line(s["session_id"]):      # the waiting seat's moves are refused meanwhile: no clock ends the table
            return GOES_ON
        state = SessionState.from_dict(s["state"])
        state = await _with_beacon(module, s["session_id"], state)   # a result on time needs the round
        now_ts = rand_game.now().timestamp()
        rnd = await _round_out(module, state, relay_only=True)    # a hold only for a round the relay needs
        held = bool(rnd) and beacon.available(rnd, rand_game.beacon_now(now_ts))
        if held:
            state = _hold_for_beacon(module, s, state, rnd, now_ts)    # unread: wait, the clocks stand still
        is_over, outcome = module.is_terminal(state)
        # the stated void only for a round lost for good at a table nobody has moved at since the hold began: a
        # game still being played goes on (its round is needed only to settle, and every player can read it)
        lost = held and not is_over and rand_game.beacon_lost(rnd, now_ts) \
            and _still_for(state, now_ts) >= rand_game.BEACON_GIVE_UP_S
        if lost:
            is_over, outcome = True, rand_game.beacon_lost_outcome(rnd)
        elif is_over and _is_move_clock_end(module, state, outcome):
            # a table held to due rounds (B-DUE-1): the end on time names its due round and stores that round's drand
            # signature (B-DUE-2); until the relay can read it the table stands still, and only a round lost for good voids it
            state, is_over, outcome = await _stamp_due(module, s, state, outcome, now_ts)
            lost = bool(outcome.get("beacon_lost"))
    except Exception as e:  # noqa: BLE001 — one unreadable session must not stop the sweep
        # gamify-all review: the first timed session the sweep could not read raised out
        # of it, so no later session (of this game or any after it) was ever ended on time.
        _log_skipped(s, e)
        return SKIPPED
    if is_over and not lost and _spared_for_restart(module, s["session_id"], state, outcome):
        is_over = False        # a move limit that ran out around the relay's own downtime: the table goes on for now
    if not is_over:
        await _tell_reveals_due(module, s, state)
        if rnd and not module.HAS_CLOCK_PHASE and s["session_id"] not in _ROUND_WATCH:
            _watch_round(s["session_id"])      # a wait a restart lost (B-HOLD-3): the sweep starts it again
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
    if module.USES_RAND or lost:     # one end, in one write: the round the clock's result came from, the result, no pending seat
        ended = _store_clock_end(s["session_id"], state, outcome, loaded=(s["state"].get("metadata") or {}), claim=True)
        if ended is None:
            return GOES_ON
        s = {**s, "state": ended}
    elif not rs.claim_session_status(s["session_id"], "active", "completed", end={"outcome": outcome}):
        return GOES_ON
    await _finish_session(s["session_id"], s, module, outcome)
    return ENDED


def _spared_for_restart(module, session_id: str, state: SessionState, outcome: Any) -> bool:
    """Whether an end on a move limit waits because the relay started a moment ago (`restart_grace`): a seat is never timed
    out for the relay's downtime. Never a table held to due rounds (its end is a drand round, B-DUE-1: its downtime is a
    hold instead, `hold_for_restart`), and never an end that is not a deadline's (a win, a seat's own leave)."""
    if due_rounds.keeps_to_rounds(module, state.metadata) or not due_rounds.deadline_term(outcome):
        return False
    return restart_grace.in_grace(session_id, state.data.get("move_time_limit_s"))


def hold_for_restart(module, s: dict, started: float | None = None) -> bool:
    """A table held to due rounds that was running when the relay started: the relay's own downtime is a hold on it
    (B-HOLD-1). If its due round fell while the relay was down (or falls inside the grace after start), the wait mark
    (`rand_game.note_wait`, the mark a hold on an unread round leaves) is put at the start, so the due round counts from the
    first round after it (`due_rounds.counted_from`) and the seat is not timed out for a move it could not deliver. The
    relay's word: it only moves a due round later, and an end that rests on it reads "unverified" in every reader
    (`due_rounds.held_end`). The start is the release of the downtime (a relay keeps no record of when it went down; the
    start is the latest honest value, and a later release only moves the deadline further, never earlier). True when it wrote a mark.
    `started`: the release of another wait of the relay's own (a log it could not write, `owed`)."""
    started = restart_grace.STARTED_AT if started is None else started
    if started is None:
        return False
    state = SessionState.from_dict(s["state"])
    found = due_rounds.restart_hold(module, state.data, state.metadata, started,
                                    restart_grace.grace_s(state.data.get("move_time_limit_s")))
    if found is None:
        return False
    rnd, mark = found
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        fresh = stored_now(conn, s["session_id"], s["step_number"])        # the row as it is now (S9), as `_hold_for_beacon`
        if fresh is None:
            return False
        data, meta = rand_game.note_wait(fresh["data"], fresh.get("metadata") or {}, rnd, mark, None)    # no clock key: only the mark
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ? AND step_number = ? AND status = 'active'",
                     (json.dumps(attempt_store.carried(conn, s["session_id"], {**fresh, "data": data, "metadata": meta})),
                      s["session_id"], s["step_number"]))
    relay_state.logger.info("restart_hold", extra={"session_id": s["session_id"], "round": rnd})
    return True


def _every(fetch, limit: int):
    """Every row `fetch(limit, after_id)` can give, a page at a time by session id. A table that is held (or whose due round is still open) keeps its `updated_at` sweep after sweep, so
    a cap on the oldest alone starves every table past the first `limit` of them."""
    rows = fetch(limit, "")
    while rows:
        yield from rows
        if len(rows) < limit:
            return        # (an unreadable row the fetch skipped can end it a page early; the next sweep goes on)
        rows = fetch(limit, max(r["session_id"] for r in rows))


def _every_active(module_type: str, limit: int):
    return _every(lambda n, after: rs.active_sessions_of(module_type, n, after), limit)


def _every_idle(before: str, limit: int):
    return _every(lambda n, after: rs.idle_sessions(before, SERVICE_MODULE, n, after), limit)


def rearm_timers(limit: int = 200) -> int:
    """After a start: the in-memory timers a restart lost (a game's clock timer, its wait for a round it cannot read yet,
    the turn notice or reminder still to be sent) for every running table that has them, from what is stored. Returns how
    many tables it looked at; the sweep does the same lazily for a table it finds without a timer."""
    n, running = 0, []
    for module_type in sorted(MODULE_REGISTRY):
        module = get_interaction_module(module_type)
        if not module.TIMED:
            continue
        for s in _every_active(module_type, limit):
            try:
                running.append(s["session_id"])
                if due_rounds.keeps_to_rounds(module, (s.get("state") or {}).get("metadata")):
                    hold_for_restart(module, s)      # the downtime is a hold on a table held to due rounds (B-HOLD-1)
                _watch_table(s["session_id"], module)
                _restart(_TURN_WAIT, s["session_id"], _after_restart(s["session_id"]))
                n += 1
            except Exception:  # noqa: BLE001 — the sweep tries again
                continue
    restart_grace.note_running(running)      # only these were on a clock while the relay was down
    return n


def _is_move_clock_end(module, state: SessionState, outcome: Any) -> bool:
    """Whether `outcome` is a table's end that rests on a move deadline (a timeout, or the forfeit a late play leaves for the
    reveals to settle: `BeaconGame.end_on_deadline`, decided from the data) at a table held to due rounds, and no clock end
    is stored yet."""
    return (due_rounds.keeps_to_rounds(module, state.metadata) and not state.metadata.get("clock_end")
            and module.end_on_deadline(rand_game.ruled(state.data, state.metadata), outcome))


async def _stamp_due(module, s: dict, state: SessionState, outcome: dict[str, Any], now_ts: float,
                     ) -> tuple[SessionState, bool, dict[str, Any]]:
    """`(state, is_over, outcome)` of an end on a move deadline of a table held to due rounds: the outcome with the round it
    was due before and that round's drand signature (`due_rounds.END_ROUND`, `END_SIGNATURE`), never before the round is
    published (B-DUE-2). A due round published but out of the relay's reach is a wait: the table is NOT ended and its move
    clock is NOT started again (nobody may move, the due round is out; the next sweep asks again, so no seat gets a new limit
    for the relay's wait), and only a round still unread after the give-up time (`rand_game.BEACON_GIVE_UP_S`, 72 hours,
    B-LOST-1) ends it, as the stated void. A table whose due round cannot be computed has only the relay's clock: it ends as
    it did, unstamped, and its record reads "unverified"."""
    due = module.due_round(rand_game.ruled(state.data, state.metadata))
    if due is None:
        return state, True, outcome
    sig = await run_in_threadpool(beacon_route.signature, int(due))
    if sig:
        return state, True, {**outcome, due_rounds.END_ROUND: int(due), due_rounds.END_SIGNATURE: sig}
    if beacon.available(due, rand_game.beacon_now(now_ts)):
        state = _hold_for_beacon(module, s, state, int(due), now_ts, clocks=False)
        if rand_game.beacon_lost(due, now_ts) and _still_for(state, now_ts) >= rand_game.BEACON_GIVE_UP_S:
            return state, True, rand_game.beacon_lost_outcome(due)
    return state, False, {}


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
        for s in _every_active(module_type, limit):
            try:
                done = await _end_on_time(module, s)
            except Exception as e:  # noqa: BLE001 — nor may a notice or an end's follow-up stop the other tables
                _log_skipped(s, e)
                done = SKIPPED
            if done == SKIPPED:
                counts["skipped"] = counts.get("skipped", 0) + 1
            elif done == ENDED:
                counts[key] += 1
    counts["challenges_expired"] = await _sweep_expired_challenges(limit)
    counts["unconfirmed_ended"] = await sweep_unconfirmed(limit)     # B-COMMIT-6: the lazy twin of a table's timer
    return counts


async def _sweep_expired_challenges(limit: int) -> int:
    """quests:v4: end challenges nobody took before they expired — unstarted, so no fault, holds released."""
    from emporia import challenges as C
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT * FROM sessions WHERE status = 'waiting' AND config_json LIKE '%\"challenge\"%' "
                            "ORDER BY created_at").fetchall()
    n = 0
    for r in rows:
        if n >= limit:      # a cap on the rows read would let long-lived challenges starve the expired ones behind them
            break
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
        sql += " AND s.session_id IN (SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL)"
        args += (agent_id,)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(sql + " ORDER BY s.created_at", args).fetchall()
    n = 0
    for r in rows:
        try:
            s = rs._session_row_to_dict(r)
        except ValueError:
            continue
        if is_priced(s.get("payment_rules") or {}) and await _abandon(s, reason="this relay does not take priced deals") is not None:
            n += 1
            relay_state.logger.info("priced_deal_ended", extra={"session_id": s["session_id"]})
    return n


def _idle_hours() -> float:
    try:
        return float(os.environ.get("EMPORIA_SESSION_IDLE_HOURS", "24"))
    except ValueError:
        return 24.0


def _due_pending(s: dict) -> bool:
    """Whether a table held to due rounds still waits inside its due round (not published yet): its move limit, not the idle
    limit, decides it (B-DUE-1: a time bank's deadline can lie past the 24-hour idle limit). Never past the 72-hour give-up."""
    try:
        module = get_interaction_module(s["module_type"])
        state = SessionState.from_dict(s["state"])
        if not due_rounds.keeps_to_rounds(module, state.metadata):
            return False
        due = module.due_round(rand_game.ruled(state.data, state.metadata))
        return due is not None and round_gate.due_open(due, rand_game.beacon_now())
    except Exception:  # noqa: BLE001 - an unreadable table is swept as it always was
        return False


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
    from emporia import challenges as C
    before = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    capped = (datetime.now(UTC) - timedelta(seconds=rand_game.BEACON_GIVE_UP_S)).isoformat()
    for s in _every_idle(before, limit):
        from emporia.routes.sessions.owed import owes_line
        if owes_line(s["session_id"]):
            continue
        if _due_pending(s) and str(s.get("updated_at") or "") > capped:
            continue          # a marked table still inside its due round (a time bank can reach past the idle limit): the deadline sweep ends it
        if s["status"] == "waiting" and (ch := C.of(s)) and ch.get("expires_at") and not C.expired(ch):
            continue          # its creator said how long it waits (up to 7 days): `_sweep_expired_challenges` ends it then
        if await _abandon(s, reason=f"no action for {hours:g}h") is not None:
            counts["idle_abandoned"] += 1
    return counts


async def _end_unoffered_games(limit: int) -> int:
    """Abandon each unfinished session of an `emporia:` game this relay does not offer: no move on it is accepted, so
    nothing can finish it. It goes through `_abandon` like any ended game (a status change, never a delete), so
    a members-only game with posts keeps its row, which is what holds those posts closed to others."""
    from emporia.session_rows import PRUNABLE_PREFIX
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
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
from emporia.routes.sessions.clocks import _CLOCK_WATCH, _ROUND_WATCH, _announce_clock_phase, _watch_clock, _watch_round, _watch_table
from emporia.routes.sessions.constants import SERVICE_MODULE
from emporia.routes.sessions.finish import _abandon, _finish_session, _store_clock_end
from emporia.routes.sessions.rand_commits import _with_beacon, sweep_unconfirmed
from emporia.routes.sessions.reminders import _TURN_WAIT, _after_restart, _restart

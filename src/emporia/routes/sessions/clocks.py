"""The clock phases of a game, the watch over them, the opening of the first turn and `_start`. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from emporia import relay_server as rs
from emporia.rand_game import ruled, session_data
from emporia.routes.session_notify import turn_notice
from emporia.module_sdk import (
    SessionState,
    get_interaction_module,
)


#: The phase each table last announced from the clock (game -> (phase, round)), so it is told once.
_CLOCK_TOLD: dict[str, tuple[Any, Any]] = {}


#: One timer per table whose rounds close on the clock: it wakes at the current phase's deadline.
_CLOCK_WATCH: dict[str, asyncio.Task] = {}


CLOCK_GRACE_S = 2.0


async def _announce_clock_phase(session_id: str, wait: bool = False) -> bool:
    """Tell the players of a phase that opened on the clock, with no move (a Tesseract round nobody sealed in closes
    at its deadline and the next opens; no move means no wake, and the table went on with nobody told). Once per
    phase; the players are told when its draw is stored, as after a move (in the background unless `wait`: the sweep
    must not stand still for one table's draw). True when it told anyone."""
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        return False
    module = get_interaction_module(s["module_type"])
    if not module.HAS_CLOCK_PHASE:
        return False
    data = ((s.get("state") or {}).get("data") or {})
    now = datetime.now(UTC).timestamp()
    try:
        cp = module.clock_phase(ruled(data, (s.get("state") or {}).get("metadata")), now)
    except Exception:  # noqa: BLE001 — nothing to say then
        return False
    if not cp or not cp["pending"] or now >= float(cp["deadline"]):
        return False
    key = (cp["phase"], cp["epoch"])
    if key == (data.get("phase"), data.get("epoch")) or _CLOCK_TOLD.get(session_id) == key:
        return False          # a move already announced it, or this did
    _CLOCK_TOLD[session_id] = key
    step = int(s.get("step_number") or 0)
    tell = _tell_when_drawn(session_id, list(cp["pending"]), step, {"opened_on_clock": True})
    if wait:
        await tell
    else:
        _schedule(tell)
    _remind_later(session_id, list(cp["pending"]), step, data)
    return True


def _forget_clock(session_id: str) -> None:
    """A table that ended keeps no clock state: its announced phase and its timer go."""
    _CLOCK_TOLD.pop(session_id, None)
    task = _CLOCK_WATCH.pop(session_id, None)
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()


def _watch_clock(session_id: str) -> None:
    """(Re)start the table's clock timer: at the current phase's deadline it announces whatever phase the clock
    opened, then waits for the next deadline. One per table; a game without `clock_phase` has none."""
    old = _CLOCK_WATCH.pop(session_id, None)
    if old is not None and not old.done() and old is not asyncio.current_task():
        old.cancel()
    try:
        task = _schedule(_clock_tick(session_id))
    except RuntimeError:          # no running loop (a synchronous caller): the sweep is the backstop
        return
    _CLOCK_WATCH[session_id] = task
    task.add_done_callback(lambda t, k=session_id: _CLOCK_WATCH.pop(k, None) if _CLOCK_WATCH.get(k) is t else None)


async def _clock_tick(session_id: str) -> None:
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        _CLOCK_TOLD.pop(session_id, None)
        return
    module = get_interaction_module(s["module_type"])
    if not module.HAS_CLOCK_PHASE:
        return
    try:
        cp = module.clock_phase(session_data(s), datetime.now(UTC).timestamp())
    except Exception:  # noqa: BLE001 — the sweep is the backstop
        return
    if not cp:
        _CLOCK_TOLD.pop(session_id, None)
        return
    if datetime.now(UTC).timestamp() >= float(cp["deadline"]) + CLOCK_GRACE_S:
        return                # the last phase is over: the sweep ends the table (no tick every few seconds till then)
    await asyncio.sleep(max(0.0, float(cp["deadline"]) - datetime.now(UTC).timestamp()) + CLOCK_GRACE_S)
    await _announce_clock_phase(session_id, wait=True)
    _watch_clock(session_id)


async def _tell_when_open(session_id: str, opens_at: datetime) -> None:
    """At `opens_at`, tell whoever the game waits on that it is their turn, if nobody has moved yet."""
    await asyncio.sleep(max(0.0, (opens_at - datetime.now(UTC)).total_seconds()) + 1.0)
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active" or int(s.get("step_number") or 0) != 0:
        return
    data = ((s.get("state") or {}).get("data") or {})
    # Whom the game waits on: a simultaneous phase's pending players, else the one whose turn it is (bargain and
    # liar's dice say TURN_ORDER = False because a reveal is anyone's, but their offers and bids go in turn).
    module = get_interaction_module(s["module_type"])

    async def drawn_now(sess: dict[str, Any]) -> tuple[dict[str, Any], list[str] | None]:
        # The draw is stored in the game only when someone moves; until then it is read from the beacon cache, as the
        # game view does (found live 11-21, sess_6d9713a97d9b: nothing was stored, the tries ran out, nobody was told).
        stored = ((sess.get("state") or {}).get("data") or {})
        if module.first_to_move(stored) != []:
            return stored, module.first_to_move(stored)
        try:
            st = SessionState.from_dict(sess["state"])
            if module.beacon_round(st) is not None:
                st = await _with_beacon(module, session_id, st)
            return st.data, module.first_to_move(st.data)
        except Exception:  # noqa: BLE001 — the stored state answers then
            return stored, module.first_to_move(stored)

    data, drawn = await drawn_now(s)
    for _ in range(FIRST_MOVER_TRIES):
        if drawn != []:
            break
        # the draw is not published yet: ask again shortly
        await asyncio.sleep(FIRST_MOVER_WAIT_S)
        s = rs.load_session(session_id)
        if not s or s.get("status") != "active" or int(s.get("step_number") or 0) != 0:
            return
        data, drawn = await drawn_now(s)
    if drawn is not None:
        waiting = drawn           # a drawn first mover: only that player is told (`[]` after the tries: nobody)
    else:
        waiting = (_waiting_on(s, data) if ("pending" in data or s.get("current_agent"))
                   else list(s.get("participants") or []))
    for agent in waiting:
        await rs.broadcast_to_agent(agent, turn_notice(session_id, s, step=0, reason="opening"))
    _remind_later(session_id, list(waiting), 0, data)
    if module.HAS_CLOCK_PHASE:
        _watch_clock(session_id)            # a first round nobody seals in still tells the next


async def _start(session_id: str, s: dict[str, Any], participants: list[str],
                 payment_rules: dict[str, Any]) -> None:
    """Build the opening state and tell every participant the session began."""
    module = get_interaction_module(s["module_type"])
    state = module.initial_state(participants, s["config"])
    rs.save_session(
        session_id=session_id,
        module_type=s["module_type"],
        config=s["config"],
        payment_rules=payment_rules,
        state=state,
        current_agent=state.current_agent,
        step_number=0,
        status="active",
        participants=participants,
        created_at=s["created_at"],
        updated_at=datetime.now(UTC).isoformat(),
    )
    opens_at = _first_turn_opens_at(state.data)
    for p in participants:
        await rs.broadcast_to_agent(p, {
            "type": "session_started",
            "session_id": session_id,
            "module_type": s["module_type"],
            "participants": participants,
            # P92: who moves first, so the first mover is told it is their turn
            # without having to fetch the session to find out.
            # (left out when the game draws its first mover later: seat A is only the first seat then)
            **({} if module.first_to_move(state.data) is not None else {"current_agent": state.current_agent}),
            **({"opens_at": opens_at.isoformat()} if opens_at else {}),
        })
    if opens_at:
        # 11-10 live test: a game that deals from a public draw (bargain, liar's dice) opens its first turn when
        # the draw publishes, about a minute later. The first mover was told "you move first" at once, found
        # nothing dealt, and nothing woke it again: it timed out. Tell the players when the turn really opens.
        _schedule(_tell_when_open(session_id, opens_at))
        return
    if not module.TURN_ORDER:
        # P136: a simultaneous game waits on everyone from the first move.
        for p in state.data.get("pending") or participants:
            await rs.broadcast_to_agent(p, turn_notice(session_id, s, step=0, reason="start"))
    # the first mover(s) get the same half-clock reminder as any later mover
    first = (list(state.data.get("pending") or participants) if not module.TURN_ORDER
             else ([state.current_agent] if state.current_agent else []))
    _remind_later(session_id, first, 0, state.data)
    if module.HAS_CLOCK_PHASE:
        _watch_clock(session_id)


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.rand_commits import _with_beacon
from emporia.routes.sessions.reminders import (
    FIRST_MOVER_TRIES,
    FIRST_MOVER_WAIT_S,
    _first_turn_opens_at,
    _remind_later,
    _schedule,
    _tell_when_drawn,
    _waiting_on,
)

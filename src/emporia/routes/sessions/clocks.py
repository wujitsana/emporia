"""The clock phases of a game, the watch over them, the opening of the first turn and `_start`. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from emporia import game_settings, rand
from emporia import relay_server as rs
from emporia.beacon_game import Draws, needed_round
from emporia.frame_types import SIMULTANEOUS_TABLES
from emporia.rand_game import ruled, session_data
from emporia.routes.session_notify import turn_notice
from emporia.module_sdk import (
    SessionState,
    get_interaction_module,
)
from emporia import relay_state


#: The phase each table last announced from the clock (game -> (phase, round)), so it is told once.
_CLOCK_TOLD: dict[str, tuple[Any, Any]] = {}


#: One timer per table whose rounds close on the clock: it wakes at the current phase's deadline.
_CLOCK_WATCH: dict[str, asyncio.Task] = {}


CLOCK_GRACE_S = 2.0


async def _announce_clock_phase(session_id: str) -> bool:
    """Tell the players of a phase that opened on the clock, with no move (a Tesseract round nobody sealed in closes
    at its deadline and the next opens; no move means no wake, and the table went on with nobody told). Once per
    phase; the players are told when its draw is stored, as after a move. True when it had one to announce."""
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
    _restart(_TURN_WAIT, session_id, _tell_when_drawn(session_id, list(cp["pending"]), step, {"opened_on_clock": True}))
    return True


#: One wait per table for a round it cannot go on without that this relay cannot read yet (`_end_when_read`).
_ROUND_WATCH: dict[str, asyncio.Task] = {}


def _forget_clock(session_id: str) -> None:
    """A table that ended keeps no clock state: its announced phase, its timers and its wait to tell a turn go."""
    _CLOCK_TOLD.pop(session_id, None)
    for watch in (_CLOCK_WATCH, _ROUND_WATCH, _TURN_WAIT):
        task = watch.pop(session_id, None)
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()


def _watch_clock(session_id: str) -> None:
    """(Re)start the table's clock timer: at the current phase's deadline it announces whatever phase the clock
    opened, then waits for the next deadline. One per table; a game without `clock_phase` has none. The wait for a
    round the table cannot go on without starts with it (`_watch_round`)."""
    _restart(_CLOCK_WATCH, session_id, _clock_tick(session_id))
    _watch_round(session_id)


def _watch_round(session_id: str) -> None:
    """(Re)start the table's wait for the round it cannot go on without (`_end_when_read`). One per table."""
    _restart(_ROUND_WATCH, session_id, _end_when_read(session_id))


def _waits_on_rounds(module) -> bool:
    """Whether a game's end can wait on a drand round the relay has to read: a game that commits to a round
    (`USES_RAND`) or that declares its draws (a creation round: dealt Blotto)."""
    return bool(getattr(module, "USES_RAND", False)) or isinstance(getattr(module, "DRAWS", None), Draws)


def _watch_table(session_id: str, module) -> None:
    """Start what watches a table after it opened or a move was made (B-HOLD-3): a game with clock phases has its
    clock timer (which starts the wait for its round with it); every other game that waits on a round has the wait
    alone, so it ends the moment the last round lands, by the path the sweep takes."""
    if module.HAS_CLOCK_PHASE:
        _watch_clock(session_id)
    elif _waits_on_rounds(module):
        _watch_round(session_id)


async def _end_when_read(session_id: str) -> None:
    """A table whose last move came before the round its end needs could be read (every seat reveals its secret
    within seconds of the last round's time, before the relay could read it) stayed active until the deadline sweep's
    next run, minutes later. This waits for the round the relay itself needs to go on (`needed_round`), from its time
    on (asked at a growing pace, `_late_draw`), and once it is read looks at the table as the sweep does
    (`sweeps._end_on_time`): the game ends when its round lands. Every game that waits on a round has it
    (`_watch_table`: started when the table opens and after each move; a game with clock phases starts it with its
    clock timer). A move made meanwhile hands the wait to its own; the sweep is the lazy twin and restarts a wait a
    restart lost. Nothing to wait for (every round read, none named): it returns."""
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        return
    module = get_interaction_module(s["module_type"])
    rnd = await _round_unread(module, session_id, s, relay_only=True)
    if rnd is None:
        return
    await asyncio.sleep(max(0.0, rand.round_time(rnd) - datetime.now(UTC).timestamp()))
    step = int(s.get("step_number") or 0)

    async def read(sess: dict[str, Any]) -> bool:
        return await _round_unread(module, session_id, sess, relay_only=True) != rnd

    if (s := await _late_draw(session_id, lambda now: int(now.get("step_number") or 0) == step, read)) is not None:
        await _end_on_time(module, s)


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
    await _announce_clock_phase(session_id)
    _watch_clock(session_id)


async def _round_unread(module, session_id: str, sess: dict[str, Any], *, relay_only: bool = False) -> int | None:
    """The round the table `sess` cannot go on without while this relay cannot read it (`sweeps._round_out`, on the
    game with every round it can read filled in), else None; `relay_only`: only a round the relay itself needs
    (B-HOLD-5). A session it cannot read waits on nothing, and the
    failure is logged once per session (`_UNREAD_FAILED`): a broken module would otherwise lose its wakes unseen."""
    try:
        return await _round_out(module, await _with_beacon(module, session_id, SessionState.from_dict(sess["state"])),
                                relay_only=relay_only)
    except Exception as e:  # noqa: BLE001 — a view only: the notice goes out as before
        if session_id not in _UNREAD_FAILED:
            if len(_UNREAD_FAILED) >= _UNREAD_FAILED_MAX:
                _UNREAD_FAILED.clear()
            _UNREAD_FAILED.add(session_id)
            relay_state.logger.warning("beacon_round_unreadable_session",
                              extra={"session_id": session_id, "module_type": sess.get("module_type"),
                                     "error": type(e).__name__})
        return None


#: Sessions whose round could not be looked at (`_round_unread`): logged once each, for this process.
_UNREAD_FAILED: set[str] = set()
_UNREAD_FAILED_MAX = 1024


async def _tell_when_open(session_id: str, opens_at: datetime) -> None:
    """At `opens_at`, tell whoever the game waits on that it is their turn, if nobody has moved yet, and only once the
    round the opening stands on is there: a drawn first mover (Spillway, Liar's dice: the stored current agent is only
    the first seat; found live 12-08, sess_fef88f14756f), a deal, Tesseract's opening, dealt Blotto's weights. A late
    round is waited for. The hands of Bargain and the auction are read by the players, not by the relay
    (`needed_round`): when this relay cannot read that round the players may, so they are told after the short tries, and
    once more if the round comes in here with the turn still theirs."""
    await asyncio.sleep(max(0.0, (opens_at - datetime.now(UTC)).total_seconds()) + 1.0)
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active" or int(s.get("step_number") or 0) != 0:
        return
    module = get_interaction_module(s["module_type"])
    found: dict[str, Any] = {"data": (s.get("state") or {}).get("data") or {}, "first": None}

    def unmoved(now: dict[str, Any]) -> bool:
        return int(now.get("step_number") or 0) == 0

    async def drawn(sess: dict[str, Any]) -> bool:
        found["data"], found["first"] = await _first_mover_now(module, session_id, sess)
        return bool(found["first"]) or (found["first"] is None and await _round_unread(module, session_id, sess) is None)

    async def tell(sess: dict[str, Any]) -> None:
        # a drawn first mover alone; else a simultaneous phase's pending players, or the one whose turn it is
        named = "pending" in found["data"] or sess.get("current_agent")
        waiting = found["first"] or (_waiting_now(sess, found["data"]) if named else list(sess.get("participants") or []))
        await _tell_turn(session_id, sess, waiting, step=0, reason="opening")

    s, ready = await _soon_drawn(session_id, unmoved, drawn)
    if s is None:
        return
    _watch_table(session_id, module)            # a first round nobody seals in still tells the next
    if ready or (found["first"] is None and await _round_unread(module, session_id, s, relay_only=True) is None):
        await tell(s)
    if not ready and (s := await _late_draw(session_id, unmoved, drawn)) is not None:
        await tell(s)


def _draw_opens_at(module, state: SessionState) -> datetime | None:
    """When the round a new table cannot go on without is published, if that is later than now, for a game whose move
    clock starts with the table (dealt Blotto: its field weights come from a round named at creation, and no
    commitment is taken before them). Its first turn opens then all the same, and is told then."""
    rnd = needed_round(module, state)
    if not rnd:
        return None
    return _first_turn_opens_at({"turn_started_at": datetime.fromtimestamp(rand.round_time(int(rnd)), UTC).isoformat()})


async def _start(session_id: str, s: dict[str, Any], participants: list[str],
                 payment_rules: dict[str, Any]) -> None:
    """Build the opening state and tell every participant the session began."""
    module = get_interaction_module(s["module_type"])
    state = module.initial_state(participants, s["config"])
    if module.USES_RAND:
        state = state_the_rule(state, s["config"], participants)      # B-COMMIT-6: the closed-table rule, in metadata
    if game_settings.withholds(module) and game_settings.marked((payment_rules or {}).get("signed_settings"), participants):
        state = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                             metadata={**state.metadata, game_settings.WITHHOLD_KEY: True})   # B-WITHHOLD-2: all signed it
    if getattr(module, "CLOCK_ROUNDS", "") and game_settings.marked((payment_rules or {}).get("signed_settings"), participants,
                                                    game_settings.GUARD_CLOCK_ROUNDS):
        state = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                             metadata={**state.metadata, game_settings.CLOCK_ROUNDS_KEY: True})   # B-DUE-1: every seat signed it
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
    watch_confirmation(session_id, state)    # an owed seat with no confirmation by the cutoff ends the table
    keep_table_round(module, state)      # the round its draws come from is in the relay's cache once published
    if module.USES_RAND or module.creation_round(state.data) is not None:
        rs.wake_beacon_clock()           # play begins on a reading of the relay's clock at most a minute old
    opens_at = _first_turn_opens_at(state.data) or _draw_opens_at(module, state)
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
            # every seat moves at once: no one "moves first" (a 2.1.2 plugin ignores this and says what it did)
            **({"simultaneous": True} if s["module_type"] in SIMULTANEOUS_TABLES else {}),
        })
    if opens_at:
        # 11-10 live test: a game that deals from a public draw (bargain, liar's dice) opens its first turn when
        # the draw publishes, about a minute later. The first mover was told "you move first" at once, found
        # nothing dealt, and nothing woke it again: it timed out. Tell the players when the turn really opens.
        _restart(_TURN_WAIT, session_id, _tell_when_open(session_id, opens_at))
        return
    if not module.TURN_ORDER:
        # P136: a simultaneous game waits on everyone from the first move.
        for p in state.data.get("pending") or participants:
            await rs.broadcast_to_agent(p, turn_notice(session_id, s, step=0, reason="start"))
    # the first mover(s) get the same half-clock reminder as any later mover
    first = (list(state.data.get("pending") or participants) if not module.TURN_ORDER
             else ([state.current_agent] if state.current_agent else []))
    _remind_later(session_id, first, 0, state.data)
    _watch_table(session_id, module)


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.rand_commits import _with_beacon, keep_table_round, state_the_rule, watch_confirmation
from emporia.routes.sessions.reminders import (
    _TURN_WAIT,
    _first_mover_now,
    _first_turn_opens_at,
    _late_draw,
    _remind_later,
    _restart,
    _soon_drawn,
    _tell_turn,
    _tell_when_drawn,
    _waiting_now,
)
from emporia.routes.sessions.sweeps import _end_on_time, _round_out

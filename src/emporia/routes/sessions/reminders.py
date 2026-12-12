"""The reminders: who is waited on, the nudge that follows a quiet turn, the wait for a draw. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.rand_game import BEACON_GIVE_UP_S, ruled
from emporia import rand as rand_module
from emporia.frame_types import MOVE_LANDED
from emporia.routes.session_notify import move_landed, turn_notice
from emporia.module_sdk import (
    SessionState,
    get_interaction_module,
)
from emporia import relay_state


_PENDING_TASKS: set[asyncio.Task] = set()


def _schedule(coro) -> asyncio.Task:
    """Run `coro` in the background, holding a reference so it is not collected mid-sleep."""
    task = asyncio.get_running_loop().create_task(coro)
    _PENDING_TASKS.add(task)
    task.add_done_callback(_PENDING_TASKS.discard)
    return task


#: The scheduled move reminders, one per (game, player): cancelled when that player moves or the game ends.
_REMINDERS: dict[tuple[str, str], asyncio.Task] = {}


def _cancel_reminders(session_id: str, agent: str | None = None) -> None:
    """Drop the reminder scheduled for `agent` in a game (every player's when `agent` is None)."""
    for key in [k for k in _REMINDERS if k[0] == session_id and (agent is None or k[1] == agent)]:
        _REMINDERS.pop(key).cancel()


def _waiting_on(s: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Whom a game waits on: a simultaneous phase's pending players (the key, even when empty: everyone has moved),
    else the player whose turn it is."""
    gone = leavers.out_of((s.get("state") or {}).get("metadata"))      # a seat that left a running table is waited on no more
    if "pending" in data and isinstance(data["pending"], (list, tuple, set)):
        return [p for p in data["pending"] if p not in gone]
    return [s["current_agent"]] if s.get("current_agent") and s["current_agent"] not in gone else []


def _waiting_now(s: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Whom a game waits on now. A game whose rounds close on the clock (Tesseract) says so itself: its stored
    `pending` is the one of the last move, stale once a round closed with no move."""
    module = get_interaction_module(s["module_type"]) if s.get("module_type") else None
    meta = (s.get("state") or {}).get("metadata")
    if module is not None and leavers.out_of(meta):     # a table that lost a seat: the game as its rules read it without it
        try:
            data = module.in_play(SessionState(data=data, current_agent=s.get("current_agent") or "",
                                               step_number=int(s.get("step_number") or 0), metadata=meta or {})).data
        except Exception:  # noqa: BLE001 — the stored answer then
            pass
    if module is not None and module.HAS_CLOCK_PHASE:
        try:
            cp = module.clock_phase(ruled(data, (s.get("state") or {}).get("metadata")), datetime.now(UTC).timestamp())
            if cp is not None:
                return list(cp["pending"])
        except Exception:  # noqa: BLE001 — the stored answer then
            pass
    return _waiting_on(s, data)


async def _first_mover_now(module, session_id: str, sess: dict[str, Any]) -> tuple[dict[str, Any], list[str] | None]:
    """The game's data and whom `module.first_to_move` names, for a game whose first mover is drawn: `[]` while the
    draw is not published, None for a game that draws none. The draw is stored in the game only when someone moves;
    until then it is read from the beacon cache, as the game view does (found live 11-21, sess_6d9713a97d9b:
    nothing was stored, the tries ran out, nobody was told)."""
    meta = (sess.get("state") or {}).get("metadata")
    stored = leavers.carried((sess.get("state") or {}).get("data") or {}, meta)     # with the seats that left a running table
    if module.first_to_move(stored) != []:
        return stored, module.first_to_move(stored)
    try:
        st = SessionState.from_dict(sess["state"])
        if module.beacon_round(st) is not None:
            st = await _with_beacon(module, session_id, st)
        read = leavers.carried(st.data, meta)
        return read, module.first_to_move(read)
    except Exception:  # noqa: BLE001 — the stored state answers then
        return stored, module.first_to_move(stored)


async def _waiting_at(session_id: str, s: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Whom a game waits on now, for a reminder. Before the first move of a game that draws its first mover the
    stored current agent is only the first seat (found live 12-08, sess_fef88f14756f: Liar's dice told its creator,
    and the drawn first bidder's reminder was dropped), so the drawn player is read as the opening notice reads it.
    With the draw out of reach, a game that keeps no `pending` list waits on nobody the relay can name."""
    if int(s.get("step_number") or 0) == 0 and s.get("module_type"):
        try:
            module = get_interaction_module(s["module_type"])
            if module.first_to_move(data) is not None:
                _, drawn = await _first_mover_now(module, session_id, s)
                if drawn:
                    return list(drawn)
                if "pending" not in data:
                    return []
        except Exception:  # noqa: BLE001 — the stored answer then, except where it is only the first seat
            if "pending" not in data:
                return []
    return _waiting_now(s, data)


def _first_turn_opens_at(data: dict[str, Any]) -> datetime | None:
    """When a new game's first turn opens, if that is later than now (a game dealt from a public draw)."""
    raw = data.get("turn_started_at") or data.get("phase_started_at")
    try:
        at = datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
    except ValueError:
        return None
    if at is None:
        return None
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    return at if at > datetime.now(UTC) + timedelta(seconds=1) else None


#: The share of a move clock after which a player that has not moved is reminded once.
REMIND_AT = 0.5


def _remind_later(session_id: str, agents: list[str], step: int, data: dict[str, Any], reveal: bool = False) -> None:
    """Once, at half the move (or reveal) clock, tell each player the game still waits on that it is their turn. A
    model turn can fail for reasons nobody sees (a provider's error): without this the game simply timed out
    (live run 11-10). No clock, no reminder."""
    try:
        limit = float(data.get("reveal_window_s" if reveal else "move_time_limit_s") or 0)
    except (TypeError, ValueError):
        return
    if limit <= 0 or not agents:
        return
    for agent in dict.fromkeys(agents):
        _cancel_reminders(session_id, agent)
        try:
            task = _schedule(_remind(session_id, [agent], step, limit * REMIND_AT, reveal))
        except RuntimeError:          # no running loop (a synchronous caller): no reminder
            return
        key = (session_id, agent)
        _REMINDERS[key] = task
        task.add_done_callback(lambda t, k=key: _REMINDERS.pop(k, None) if _REMINDERS.get(k) is t else None)


async def _remind(session_id: str, agents: list[str], step: int, delay_s: float, reveal: bool) -> None:
    await asyncio.sleep(delay_s)
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        return
    data = ((s.get("state") or {}).get("data") or {})
    if reveal:
        done = set((data.get("rand") or {}).get("reveals") or {})
        due = [a for a in agents if a not in done]
    else:
        # A turn-order game: any move since means this reminder is moot. A simultaneous game (`pending`): another
        # player's move bumps the step without serving this one, so who is still waited on decides (found live
        # 11-21, sess_1a6e290755f4: a seat's reminder was dropped by another seat's seal, and it timed out).
        if not isinstance(data.get("pending"), (list, tuple, set)) and int(s.get("step_number") or 0) != step:
            return
        waiting = set(await _waiting_at(session_id, s, data))
        due = [a for a in agents if a in waiting]
        step = int(s.get("step_number") or step)
    for agent in due:
        extra = {"reminder": True, **({"reveal": True, "reveal_by": data.get("reveal_by")} if reveal else {})}
        await rs.broadcast_to_agent(agent, turn_notice(session_id, s, step=step, reason="reminder", extra=extra))


FIRST_MOVER_TRIES, FIRST_MOVER_WAIT_S = 15, 2.0


DRAW_WAIT_MAX_S = 300.0


#: After the short tries, a draw that is still out is asked for again at a growing pace: 5 s, doubling to a minute.
LATE_DRAW_WAIT_S, LATE_DRAW_WAIT_MAX_S = 5.0, 60.0


async def _late_draw(session_id: str, same_turn, ready) -> dict[str, Any] | None:
    """The wait for a draw the short tries did not get (drand late, or out of the relay's reach for a while): the
    wake that waits asks again at a growing pace until the round counts as lost (`BEACON_GIVE_UP_S`: the sweep ends
    the game then). A miss costs little: the beacon route remembers one for a minute and more (`miss_ttl`). Returns the game as loaded once `ready(s)` says the draw is
    there; None when the game ended, moved on (`same_turn(s)` false: that turn has its own notice) or time ran out."""
    wait, waited = LATE_DRAW_WAIT_S, 0.0
    while waited < BEACON_GIVE_UP_S:
        await asyncio.sleep(wait)
        waited += wait
        wait = min(wait * 2, LATE_DRAW_WAIT_MAX_S)
        s = rs.load_session(session_id)
        if not s or s.get("status") != "active" or not same_turn(s):
            return None
        try:
            if await ready(s):
                return s
        except Exception:  # noqa: BLE001 — a read that failed is asked again
            continue
    return None


def _turn_key(module, s: dict[str, Any]) -> Any:
    """What stays the same while a game waits on the same turn: its step, or, for a game whose phase several players
    move in and the clock can close (Tesseract), the phase and its round (another seat's move changes the step and
    not the turn of the seats still pending)."""
    if module.HAS_CLOCK_PHASE:
        data = ((s.get("state") or {}).get("data") or {})
        try:
            cp = module.clock_phase(ruled(data, (s.get("state") or {}).get("metadata")), datetime.now(UTC).timestamp())
            if cp is not None:
                return cp["phase"], cp["epoch"]
        except Exception:  # noqa: BLE001 — the stored phase then
            pass
        return data.get("phase"), data.get("epoch")
    return int(s.get("step_number") or 0)


async def _tell_move_landed(session_id: str, session: dict[str, Any], module: Any, mover: str, step: int,
                            head: str | None) -> None:
    """A move landed in a game that draws from the beacon (`turn_witness.wants`: every act there carries a witness,
    Tesseract v2's seals and opens as much as a per-turn draw): tell every other seat, live, before the round the move
    names is public (the turn notice below goes out only after it). A seat's client reads the game on it and notes
    the log head's first sight (`turn_witness.note`), which is what lets it witness the next move. Only to sockets
    that declared they take the frame; never stored; never a model turn. A failure here never touches the move."""
    from emporia import turn_witness
    if not turn_witness.wants(module):
        return
    try:
        frame = move_landed(session_id, session, step=step, head=head)
        for agent in session.get("participants") or []:
            if agent != mover:
                await rs.broadcast_live_to_agent(agent, frame, MOVE_LANDED)
    except Exception:  # noqa: BLE001 — a pointer for clients; the move is saved and the turn notices still go
        relay_state.logger.warning("move_landed_not_sent", extra={"session_id": session_id}, exc_info=True)


def _draw_pending(module, state: SessionState) -> bool:
    """True when the state names a public draw the relay has not stored yet (a Tesseract round that opens when its
    drand round publishes)."""
    try:
        return bool(getattr(module, "USES_RAND", False)) and module.beacon_round(state) is not None
    except Exception:  # noqa: BLE001 — a module that cannot say is treated as drawn
        return False


async def _tell_when_drawn(session_id: str, agents: list[str], step: int, extra: dict[str, Any]) -> None:
    """Tell `agents` it is their turn once the draw the new phase opens on is published and stored, never before
    (found live 11-21, sess_1a6e290755f4: a Tesseract round's wake came a few seconds before its drand round, the
    players read `ready: false`, rightly did nothing, and nothing woke them again). The beacon is read the way the
    game view reads it; when it does not come, they are told anyway once the tries run out, and once more when the
    round is in after all (`_tell_drawn_late`): told with the draw still out, a player reads that nothing is drawn,
    does nothing, and was not woken again when the round came late (only its half-clock reminder could reach it)."""
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        return
    module = get_interaction_module(s["module_type"])
    try:
        rnd = module.beacon_round(SessionState.from_dict(s["state"]))
        if rnd:
            wait = rand_module.round_time(int(rnd)) - datetime.now(UTC).timestamp()
            await asyncio.sleep(min(max(0.0, wait), DRAW_WAIT_MAX_S))
    except Exception:  # noqa: BLE001 — the tries below still run
        pass

    async def drawn(sess: dict[str, Any]) -> bool:
        st = await _with_beacon(module, session_id, SessionState.from_dict(sess["state"]))
        return module.beacon_round(st) is None

    async def tell(sess: dict[str, Any]) -> list[str]:
        waiting = set(_waiting_now(sess, ((sess.get("state") or {}).get("data") or {})))
        due = [a for a in agents if a in waiting]
        for agent in due:
            await rs.broadcast_to_agent(agent, turn_notice(session_id, sess, reason="drawn", extra=extra,
                                                           step=int(sess.get("step_number") or step)))
        return due

    out = False                   # the draw is still out after the tries
    for _ in range(FIRST_MOVER_TRIES):
        s = rs.load_session(session_id)
        if not s or s.get("status") != "active":
            return
        try:
            if await drawn(s):
                break
        except Exception:  # noqa: BLE001 — tell them anyway
            break
        await asyncio.sleep(FIRST_MOVER_WAIT_S)
    else:
        out = True
    told = await tell(s)
    if not (out and told):
        return
    # The round may still come, late: the players the same turn still waits on are told again then, now that there
    # is something to read. Never a player whose turn it is not (`tell` asks who is waited on then), never after the
    # game moved on. Handed on, so a caller that awaits this wake (the clock's timer) goes on to its next deadline.
    key = _turn_key(module, s)
    _schedule(_tell_drawn_late(session_id, lambda now: _turn_key(module, now) == key, drawn, tell))


async def _tell_drawn_late(session_id: str, same_turn, drawn, tell) -> None:
    """The second half of `_tell_when_drawn` for a round the short tries did not get: wait for it (`_late_draw`), then
    tell whoever that same turn still waits on."""
    if (s := await _late_draw(session_id, same_turn, drawn)) is not None:
        await tell(s)


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.rand_commits import _with_beacon

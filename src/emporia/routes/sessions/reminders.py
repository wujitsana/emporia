"""The turn notices: who is waited on, when they are told, the nudge that follows a quiet turn. (Part of the `emporia.routes.sessions` package.)

One rule (every notice is a paid model turn): a seat is told once, when there is something it can do, and reminded once,
half its clock after that, only while the same turn still waits on it. After whatever changed a table (a move, a leave, an
act finished late) `_tell_waiting` looks at every seat the game waits on and at the notices stored for it since that turn
opened (`_told_since`): that a seat was waited on before does not say it was told. `_tell_or_wait` then tells it: a turn that
is open is told now (`_tell_turn`), one that opens on a draw is told when the relay has read that draw (`_tell_when_drawn`,
before the first move `clocks._tell_when_open`), however long the round takes. A table has one such wait (`_TURN_WAIT`), and
a relay that starts again sets it anew from what is stored (`_after_restart`)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import read_on_reply
from emporia import relay_server as rs
from emporia.game_kit import clock, leavers
from emporia.rand_game import BEACON_GIVE_UP_S, ruled
from emporia import rand as rand_module
from emporia.frame_types import MOVE_LANDED
from emporia.routes.session_notify import deadline_ts, move_landed, turn_notice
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


def _restart(watch: dict[str, asyncio.Task], session_id: str, coro) -> None:
    """(Re)start one of a table's timers (`_TURN_WAIT`, `clocks._CLOCK_WATCH`, `clocks._ROUND_WATCH`): the one it had is
    stopped, unless it is the one asking."""
    old = watch.pop(session_id, None)
    if old is not None and not old.done() and old is not asyncio.current_task():
        old.cancel()
    try:
        task = _schedule(coro)
    except RuntimeError:          # no running loop (a synchronous caller): the sweep is the backstop
        coro.close()
        return
    watch[session_id] = task
    task.add_done_callback(lambda t, k=session_id: watch.pop(k, None) if watch.get(k) is t else None)


#: One wait per table for a turn that is not open yet: whoever it waits on is told when it opens.
_TURN_WAIT: dict[str, asyncio.Task] = {}


#: The scheduled move reminders, one per (game, player): cancelled when that player moves or the game ends.
_REMINDERS: dict[tuple[str, str], asyncio.Task] = {}


#: The (game, player) pairs whose last signed move has not landed: refused, or its answer never finished. A reminder
#: speaks of an attempt only for these.
_ATTEMPTED: set[tuple[str, str]] = set()


def _cancel_reminders(session_id: str, agent: str | None = None) -> None:
    """Drop the reminder scheduled for `agent` in a game (every player's when `agent` is None), and its attempt."""
    for key in [k for k in _REMINDERS if k[0] == session_id and (agent is None or k[1] == agent)]:
        _REMINDERS.pop(key).cancel()
    _ATTEMPTED.difference_update([k for k in _ATTEMPTED if k[0] == session_id and (agent is None or k[1] == agent)])


def _turn_done(session_id: str, agents: list[str]) -> None:
    """These players moved, or their game ended: no reminder, and a turn notice still unread in their inbox is read (a
    bridge that connects again is handed the unread ones, and this one's step has passed)."""
    for agent in agents:
        _cancel_reminders(session_id, agent)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for agent in agents:
            read_on_reply.game(conn, agent, session_id)


def _waiting_on(s: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Whom a game waits on: a simultaneous phase's pending players (the key, even when empty: everyone has moved),
    else the player whose turn it is."""
    gone = leavers.out_of((s.get("state") or {}).get("metadata"))      # a seat that left a running table is waited on no more
    if "pending" in data and isinstance(data["pending"], (list, tuple, set)):
        return [p for p in data["pending"] if p not in gone]
    return [s["current_agent"]] if s.get("current_agent") and s["current_agent"] not in gone else []


def _in_play(module, s: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """`data` as the game's rules read it without the seats that left the running table."""
    meta = (s.get("state") or {}).get("metadata")
    if module is None or not leavers.out_of(meta):
        return data
    try:
        return module.in_play(SessionState(data=data, current_agent=s.get("current_agent") or "",
                                           step_number=int(s.get("step_number") or 0), metadata=meta or {})).data
    except Exception:  # noqa: BLE001 — the stored answer then
        return data


def _clock_phase(module, s: dict[str, Any], data: dict[str, Any]) -> dict[str, Any] | None:
    """Where a game whose rounds close on the clock (Tesseract) stands now (`clock_phase`); None for any other game."""
    if module is None or not module.HAS_CLOCK_PHASE:
        return None
    try:
        return module.clock_phase(ruled(data, (s.get("state") or {}).get("metadata")), datetime.now(UTC).timestamp())
    except Exception:  # noqa: BLE001 — the stored answer then
        return None


def mover_of(module, data: dict[str, Any], metadata: dict[str, Any] | None) -> str | None:
    """The seat whose turn it is by the game's own rules (`to_move`), read with the seats that left; None for a game that
    names none, or cannot say."""
    to_move = getattr(module, "to_move", None)
    try:
        return to_move(ruled(data, metadata)) if to_move is not None else None
    except Exception:  # noqa: BLE001 — a table whose mover cannot be read: the stored answer then
        return None


def _waiting_now(s: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Whom a game waits on now, as the game itself says it. Its stored answers are those of the last move: `pending` is
    stale once a round closed with no move (Tesseract), the current agent once the seat to move left (Liar's dice)."""
    module = get_interaction_module(s["module_type"]) if s.get("module_type") else None
    data = _in_play(module, s, data)
    if (cp := _clock_phase(module, s, data)) is not None:
        return list(cp["pending"])
    if (mover := mover_of(module, data, (s.get("state") or {}).get("metadata"))) is not None:
        return [mover]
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
    """Once, half the move (or reveal) clock from now, tell each player the game still waits on that it is their turn:
    called when they are told, so the time a turn waited for its draw is not counted. A model turn can fail for reasons
    nobody sees (a provider's error): without this the game simply timed out (live run 11-10). No clock, no reminder."""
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


def _time_left(module, s: dict[str, Any]) -> float | None:
    """Seconds until the turn's deadline as the relay reads it, or None (no clock, or it is over)."""
    state = s.get("state") or {}
    end = deadline_ts(state.get("data"), module, state.get("metadata"))
    left = end - datetime.now(UTC).timestamp() if end is not None else 0.0
    return left if left > 0 else None


async def _remind(session_id: str, agents: list[str], step: int, delay_s: float, reveal: bool) -> None:
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        return
    module = get_interaction_module(s["module_type"])
    turn = _turn_key(module, s)
    if not reveal and (left := _time_left(module, s)) is not None:
        delay_s = min(delay_s, left * REMIND_AT)       # told late (a late draw): still inside what is left of the clock
    await asyncio.sleep(delay_s)
    from emporia.routes.sessions.action import _MOVE_LOCKS      # here: loaded first, it would change the routes' order
    if lock := _MOVE_LOCKS.get(session_id):
        # A move may be on its way in (signed, not stored): at a short clock the reminder said the seat's attempt "may
        # not have gone through" about a move that then landed. Wait for it: landed, it cancels this reminder.
        async with lock:
            pass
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
        if module.HAS_CLOCK_PHASE and _turn_key(module, s) != turn:
            return                     # the clock closed that phase: the one open now has its own notice
        waiting = set(await _waiting_at(session_id, s, data))
        due = [a for a in agents if a in waiting]
        step = int(s.get("step_number") or step)
    for agent in due:
        extra = {"reminder": True, **({"attempted": True} if (session_id, agent) in _ATTEMPTED else {}),
                 **({"reveal": True, "reveal_by": data.get("reveal_by")} if reveal else {})}
        await rs.broadcast_to_agent(agent, turn_notice(session_id, s, step=step, reason="reminder", extra=extra))


FIRST_MOVER_TRIES, FIRST_MOVER_WAIT_S = 15, 2.0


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
        at = _clock_phase(module, s, data) or data
        return at.get("phase"), at.get("epoch")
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


async def _soon_drawn(session_id: str, same_turn, ready) -> tuple[dict[str, Any] | None, bool]:
    """The short tries for a draw whose time has come: `(game, True)` once `ready(game)` says it is there (or cannot
    say: a player told for nothing is better than one never told), `(game, False)` when the tries ran out, and
    `(None, False)` when the game ended or moved on (`same_turn(game)` false: that turn has its own notice)."""
    s = None
    for tried in range(FIRST_MOVER_TRIES + 1):
        if tried:
            await asyncio.sleep(FIRST_MOVER_WAIT_S)
        s = rs.load_session(session_id)
        if not s or s.get("status") != "active" or not same_turn(s):
            return None, False
        try:
            if await ready(s):
                return s, True
        except Exception:  # noqa: BLE001 — tell them anyway
            return s, True
    return s, False


async def _tell_when_drawn(session_id: str, agents: list[str], step: int, extra: dict[str, Any]) -> None:
    """Tell `agents` it is their turn once the draw the turn opens on is published and stored, never before: told
    earlier, a player reads that nothing is drawn, does nothing, and has spent a model turn (found live 11-21,
    sess_1a6e290755f4, and 12-25, sess_2e8a377c21c7: a Tesseract v2 round runs its whole clock, ten minutes, and its
    seats were told after five). The wait is the drand round's own time; a round that comes late is waited for
    (`_late_draw`), for as long as the game waits on the same turn."""
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        return
    module = get_interaction_module(s["module_type"])
    turn = _turn_key(module, s)
    try:
        if rnd := module.beacon_round(SessionState.from_dict(s["state"])):
            await asyncio.sleep(max(0.0, rand_module.round_time(int(rnd)) - datetime.now(UTC).timestamp()))
    except Exception:  # noqa: BLE001 — the tries below still run
        pass

    def same_turn(now: dict[str, Any]) -> bool:
        return _turn_key(module, now) == turn

    async def drawn(sess: dict[str, Any]) -> bool:
        st = await _with_beacon(module, session_id, SessionState.from_dict(sess["state"]))
        return module.beacon_round(st) is None

    s, ready = await _soon_drawn(session_id, same_turn, drawn)
    if s is not None and not ready:
        s = await _late_draw(session_id, same_turn, drawn)
    if s is None:
        return
    waiting = set(_waiting_now(s, (s.get("state") or {}).get("data") or {}))
    if module.HAS_CLOCK_PHASE:       # another seat may have moved in this phase meanwhile, and its move told the others
        waiting -= _told_since(module, session_id, s, agents)[0]
    await _tell_turn(session_id, s, [a for a in agents if a in waiting], reason="drawn", extra=extra,
                     step=int(s.get("step_number") or step))


async def _tell_turn(session_id: str, s: dict[str, Any], agents: list[str], *, step: int, reason: str,
                     extra: dict[str, Any] | None = None, data: dict[str, Any] | None = None) -> None:
    """Tell `agents` it is their turn, which is open now, and set the one reminder that follows. `data`: the game's data
    with the draw just read, when `s` was loaded before it."""
    for agent in agents:
        await rs.broadcast_to_agent(agent, turn_notice(session_id, s, step=step, reason=reason, extra=extra, data=data))
    _remind_later(session_id, agents, step, data if data is not None else (s.get("state") or {}).get("data") or {},
                  reveal=bool((extra or {}).get("reveal")))


async def _tell_waiting(session_id: str, s: dict[str, Any], *, extra: dict[str, Any], mover: str = "") -> list[str]:
    """Tell every seat the table `s` waits on that was not told since its turn opened, now or when it opens. `mover`: who
    just acted; it is told of a phase its act opened, never that it moves next (its tool's answer says so). Returns them."""
    module = get_interaction_module(s["module_type"])
    waiting, owed = await _still_owed(session_id, s)
    if not owed and "pending" not in ((s.get("state") or {}).get("data") or {}):
        waiting = [a for a in waiting if a != mover]
    told, _ = _told_since(module, session_id, s, waiting, reveal=bool(owed))
    untold = [a for a in waiting if a not in told]
    await _tell_or_wait(session_id, s, untold, extra={**extra, **owed})
    return untold


async def _tell_or_wait(session_id: str, s: dict[str, Any], agents: list[str], *, extra: dict[str, Any]) -> None:
    """The rule of the turn notices (see the top of this file) for untold seats a game waits on: told now when the turn is
    open, or else by the table's one wait, when it opens. A reveal needs no draw."""
    if not agents:
        return
    module, step = get_interaction_module(s["module_type"]), int(s.get("step_number") or 0)
    state = await _read_now(module, session_id, s)
    opens = _first_turn_opens_at(state.data) if step == 0 else None
    if extra.get("reveal") or not (opens or _draw_pending(module, state)):
        await _tell_turn(session_id, s, agents, step=step, reason="hand_over", extra=extra, data=state.data)
    elif step == 0:
        _restart(_TURN_WAIT, session_id, _tell_when_open(session_id, opens or datetime.now(UTC)))
    else:
        _restart(_TURN_WAIT, session_id, _tell_when_drawn(session_id, agents, step, extra))


async def _read_now(module, session_id: str, s: dict[str, Any]) -> SessionState:
    """The stored state with the draw it waits on filled in, when this relay keeps that round (a draw is stored in the game
    only by the next move). Nothing is fetched: this runs inside a move, and the table's wait fetches outside it."""
    state = SessionState.from_dict(s["state"])
    try:
        if _draw_pending(module, state):
            return await _with_beacon(module, session_id, state, fetch=False)
    except Exception:  # noqa: BLE001 — the stored state answers then
        pass
    return state


async def _still_owed(session_id: str, s: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """Whom a stored game waits on, and what their notice says besides: the reveals of a game whose play is over, or
    else a move."""
    state = s.get("state") or {}
    data = state.get("data") or {}
    if data.get("ended") and not data.get("voided") and data.get("reveal_by"):
        done = {*((data.get("rand") or {}).get("reveals") or {}), *leavers.out_of(state.get("metadata"))}
        return [p for p in s["participants"] if p not in done], {"reveal": True, "reveal_by": data["reveal_by"]}
    return await _waiting_at(session_id, s, data), {}


def _opened_at(module, s: dict[str, Any], reveal: bool) -> str | None:
    """When the turn a stored game waits on opened (UTC, as the inbox writes a time; it may lie ahead), or None for a game
    that does not say."""
    data = (s.get("state") or {}).get("data") or {}
    try:
        if reveal:
            return clock.iso(datetime.fromisoformat(data["reveal_by"]).timestamp() - float(data["reveal_window_s"]))
        data = _in_play(module, s, data)
        if (cp := _clock_phase(module, s, data)) is not None:
            return clock.iso(float(cp["opens_at"]))
        return datetime.fromisoformat(data.get("turn_started_at") or data["phase_started_at"]).astimezone(UTC).isoformat()
    except (KeyError, TypeError, ValueError):
        return None


def _told_since(module, session_id: str, s: dict[str, Any], agents: list[str], *,
                reveal: bool = False) -> tuple[set[str], set[str]]:
    """`(told, reminded)`: which of `agents` hold a notice of the turn the game waits on, stored since it opened (of the
    reveal: at any time, a game has one). The start notice of a game played in turns names its first mover, who gets no
    other. With no time to go by nobody counts as told: one notice too many is better than a turn nobody hears of."""
    told: set[str] = set()
    reminded: set[str] = set()
    opened = _opened_at(module, s, reveal)
    if not agents or not (opened or reveal):
        return told, reminded
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(
            f"SELECT agent_id, payload_json, created_at FROM agent_inbox WHERE agent_id IN ({','.join('?' * len(agents))}) "
            "AND event_type IN ('your_turn', 'session_started') AND created_at >= ? "
            "AND json_extract(payload_json, '$.session_id') = ?",
            (*agents, s["created_at"] if reveal else opened, session_id)).fetchall()
    for agent, raw, at in rows:
        frame = json.loads(raw)
        if reveal and not frame.get("reveal") and not (opened and at >= opened):
            continue
        if frame.get("type") == "your_turn" or (frame.get("current_agent") == agent and not frame.get("opens_at")):
            told.add(agent)
        if frame.get("reminder"):
            reminded.add(agent)
    return told, reminded


async def _after_restart(session_id: str) -> None:
    """A relay that stopped lost this table's wait and its reminders. From what is stored: whoever the game waits on and
    was not told since the turn opened is told (now, or when it opens); whoever was told and not reminded gets the
    reminder set again, from now."""
    s = rs.load_session(session_id)
    if not s or s.get("status") != "active":
        return
    module = get_interaction_module(s["module_type"])
    step = int(s.get("step_number") or 0)
    data = (s.get("state") or {}).get("data") or {}
    waiting, extra = await _still_owed(session_id, s)
    if not waiting and step == 0 and module.first_to_move(data) == []:
        waiting = list(s["participants"])       # the draw names the first mover: the wait below asks for it
    if module.HAS_CLOCK_PHASE:
        _CLOCK_TOLD[session_id] = _turn_key(module, s)      # this phase is looked after here: the clock does not tell it again
    if _opened_at(module, s, bool(extra)) is None and not extra:
        return                       # a game with no turn clock (a service, a review): its hand-over was told and stays stored
    told, reminded = _told_since(module, session_id, s, waiting, reveal=bool(extra))
    await _tell_or_wait(session_id, s, [a for a in waiting if a not in told], extra=extra)
    _remind_later(session_id, [a for a in waiting if a in told - reminded], step, data, reveal=bool(extra))


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.clocks import _CLOCK_TOLD, _tell_when_open
from emporia.routes.sessions.rand_commits import _with_beacon

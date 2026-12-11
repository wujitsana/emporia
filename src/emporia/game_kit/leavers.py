"""Seats that left a running table (decision MP-D4): who is out, read from the state's `metadata`.

The relay writes `state.metadata["left"] = {agent_id: {"step": n, ...}}` when a seat leaves a table that has started
(never into `data`: a client replays the signed moves and requires the replay to equal the stored `data`). A game
that plays on without a seat (`InteractionModule.PLAYS_ON_WITHOUT_A_SEAT`) reads this in its own rules: whom a phase
waits on, who is ranked last. Pure: no relay, no clock.
"""

from __future__ import annotations

from typing import Any

KEY = "left"


def left_of(metadata: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """`{agent_id: mark}` of the seats that left, in the order they left. The mark always holds `step`, the table's
    step when it left, and may hold what the game asked to keep (`InteractionModule.seat_left`)."""
    raw = (metadata or {}).get(KEY)
    if not isinstance(raw, dict):
        return {}
    return {a: (m if isinstance(m, dict) else {}) for a, m in raw.items() if isinstance(a, str)}


def out_of(metadata: dict[str, Any] | None) -> list[str]:
    """The agents that left, in the order they left."""
    return list(left_of(metadata))


def active(participants: list[str], metadata: dict[str, Any] | None) -> list[str]:
    """The seats still in the game, in seat order."""
    gone = left_of(metadata)
    return [p for p in participants if p not in gone]


def with_left(metadata: dict[str, Any] | None, leaver: str, mark: dict[str, Any]) -> dict[str, Any]:
    """`metadata` with `leaver` marked as out (a seat already out keeps its first mark)."""
    gone = left_of(metadata)
    gone.setdefault(leaver, dict(mark))
    return {**(metadata or {}), KEY: gone}


def ranked_last(outcome: dict[str, Any], metadata: dict[str, Any] | None) -> dict[str, Any]:
    """A result of a table that played on without seats that left: those seats are named in `left` and in `out` (the
    seats that did not finish), so they are ranked last and counted as a loss and a walk-away (Craft reads `left`, the
    quests and Finish read `out`). The result of a table nobody left is returned as it was."""
    gone = out_of(metadata)
    if not gone or not isinstance(outcome, dict):
        return outcome
    return {**outcome, "left": gone, "out": list(dict.fromkeys([*(outcome.get("out") or []), *gone]))}


def forfeit_outcome(participants: list[str], metadata: dict[str, Any] | None, leaver: str) -> dict[str, Any]:
    """The result of a table that `leaver` left when it cannot play on: with one seat left in the game that seat wins
    by forfeit (`outcome_type` "forfeit"); with more (a game that does not play on without a seat) the leavers are
    ranked last, as a loss, and the seats still in the game draw (`tied`). Every seat that left is in `out` and `left`
    (Craft counts a loss, Finish a seat that did not finish, standing a walk-away), `refused_by` names them for the
    quests (the seat in play is paid). The relay stores it as the table's `clock_end`."""
    from emporia.game_kit.outcome import final_outcome
    gone = out_of(metadata)
    if leaver not in gone:
        gone.append(leaver)
    in_play = [p for p in participants if p not in gone]
    base: dict[str, Any] = {"out": gone, "left": gone, "refused_by": gone, "forfeited_by": leaver,
                            "reason": f"{', '.join(gone)} left the table"}
    if len(in_play) == 1:
        return final_outcome(in_play[0], "forfeit", "forfeit", **base)
    return final_outcome(None, "draw", "forfeit", tied=in_play, **base)


def carried(data: dict[str, Any], metadata: dict[str, Any] | None) -> dict[str, Any]:
    """A read copy of `data` that carries who left (`_left`), for a reader given the data alone; `data` itself when
    nobody left. Never stored."""
    gone = left_of(metadata)
    return {**data, "_left": gone} if gone else data


def in_data(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """`{agent_id: mark}` of the seats out, from a read copy of the game's data that carries them (`rand_game.ruled`):
    for the readers that are given the data alone (a phase's clock, a view). Iterating it gives the agents."""
    raw = data.get("_left")
    return {a: (m if isinstance(m, dict) else {}) for a, m in raw.items() if isinstance(a, str)} if isinstance(raw, dict) else {}


# ── the signed leave, kept in the game's log ─────────────────────────────────────────────────────────────────

#: A leave is the seat's own signed act (`wire.signed_session_leave_payload`), logged like a move: an entry whose
#: `action` is "leave" and whose `sender` is `LEAVE_SENDER` (not a seated name, and no stable id at the top of the
#: entry, so a 2.1.2 verifier reads it as a move it cannot match to a player and says "unchecked" instead of failing
#: the game). Its `payload` is `{"agent_id", "stable_id", "at", "step"}`; its `signature` is the leaver's over
#: `(session id, stable id, at)`. The entry sits in the hash chain, after every entry logged before it.
LEAVE = "leave"
LEAVE_SENDER = "table"


def is_leave(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("action") == LEAVE and entry.get("sender") == LEAVE_SENDER


#: The action of a seat's closed-table confirmation in the public log (B-COMMIT-6): the player is the sender and the
#: signed `emporia:rand-confirm:v1` payload is the entry's payload. Like a leave it is not a move: no step, no replay.
CONFIRM = "rand_confirm"


def is_confirm(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("action") == CONFIRM and entry.get("sender") == LEAVE_SENDER \
        and "step_number" not in entry and isinstance(entry.get("payload"), dict) and entry["payload"].get("type") == "emporia:rand-confirm:v1"


def leave_entries(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in log if is_leave(e)]


#: A player's round proof (`wire.signed_round_proof_payload`, B-LOST-4) is logged the same way: sender `LEAVE_SENDER`,
#: action `ROUND_PROOF`, payload `{"agent_id", "stable_id", "round", "beacon_signature", "at"}`, the player's own
#: signature. Like a leave it is not a move (no step, no rationale), and a 2.1.2 verifier reads it as an entry it cannot
#: match to a player: "unchecked", never a failure.
ROUND_PROOF = "round_proof"


def is_round_proof(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("action") == ROUND_PROOF and entry.get("sender") == LEAVE_SENDER


def not_a_move(entry: Any) -> bool:
    """An entry of the log that is a player's own signed act about the table and not a move: a leave, a round proof,
    a closed-table confirmation. The one predicate the move checks (`step_problem`, `unsigned_move`, `stored_moves`,
    the replay) skip by."""
    return is_leave(entry) or is_round_proof(entry) or is_confirm(entry)


def round_proof_entries(log: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [e for e in log or [] if is_round_proof(e)]


def round_proof_payload(agent_id: str, stable_id: str, round_no: int, beacon_signature: str, at: str) -> dict[str, Any]:
    return {"agent_id": agent_id, "stable_id": stable_id, "round": round_no, "beacon_signature": beacon_signature,
            "at": at}


def check_round_proofs(session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                       seats: dict[str, str]) -> list[tuple[str, str, str]]:
    """The findings `(check, status, detail)` about the round proofs in the log: each must be the signature of the
    player its payload names (a seat of this table) over `wire.signed_round_proof_payload`, and carry the chain's true
    signature of its round. Nothing is found for a table with none."""
    from emporia import beacon, identity, wire
    sid = session["session_id"]
    out: list[tuple[str, str, str]] = []
    for i, e in enumerate(round_proof_entries(log)):
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        who, stable, at = str(pl.get("agent_id") or ""), str(pl.get("stable_id") or ""), str(pl.get("at") or "")
        rnd, bsig = pl.get("round"), str(pl.get("beacon_signature") or "")
        if seats.get(stable) != who or who not in (session.get("participants") or []):
            out.append(("round_proof", "fail", f"round proof {i}: {who or 'an unnamed seat'} is not the player its "
                                               "stable id names at this table"))
            continue
        key = public_keys.get(who)
        if not key:
            out.append(("round_proof", "unchecked", f"round proof {i}: no public key for {who}"))
            continue
        at_key = identity.signing_key_for(key, at)
        good = bool(at_key) and isinstance(rnd, int) and not isinstance(rnd, bool) and identity.verify(
            wire.signed_round_proof_payload(sid, stable, rnd, bsig, at), e.get("signature", ""), at_key)
        if not good:
            out.append(("round_proof", "fail", f"round proof {i} ({who}): its signature does not match what was logged"))
        elif not beacon.verify(rnd, bsig):
            out.append(("round_proof", "fail", f"round proof {i} ({who}): round {rnd}'s signature is not drand's"))
        else:
            out.append(("round_proof", "ok", f"round proof {i} ({who}): drand round {rnd}, signed by its player"))
    return out


def moves_only(log: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """`log` without the entries that are not moves (leaves, round proofs): what the moves' own checks read."""
    return None if log is None else [e for e in log if not not_a_move(e)]


def leave_payload(agent_id: str, stable_id: str, at: str, step: int, running: bool = False,
                  mark: dict[str, Any] | None = None) -> dict[str, Any]:
    """The logged payload of a leave. `running` (with the step) marks a v2 leave: its signature covers the step and that
    the table was running (`wire.signed_session_leave_v2_payload`); without it the signature is the 2.1.2 one."""
    return {"agent_id": agent_id, "stable_id": stable_id, "at": at, "step": step,
            **({"running": True} if running else {}), **({"mark": mark} if mark else {})}


#: How far from the relay's own clock a v2 leave's signed `at` may be: the relay marks the leave as the rules read the
#: table at that signed time (`seat_left(state, who, at)`), so the mark is the same for the relay, the player and every
#: verifier, and a seat cannot back-date its leave by more than this.
MARK_SKEW_S = 120


def at_ts(at: Any) -> float | None:
    """A leave's signed `at` as seconds, or None when it is not a time."""
    from emporia import wire
    when = wire.when_of(at)
    return None if when is None else when.timestamp()


def client_mark(module: Any, session: dict[str, Any], who: str, at: str) -> dict[str, Any]:
    """What `who`'s leave marks besides its step, as a client reads it from the served `session` (`module`: the game's
    class here, None when not installed): `seat_left` of a table that plays on without the seat, at the time it signs.
    {} for a forfeit, a game that keeps nothing, or a table this client cannot read: the leave then signs no mark."""
    from emporia.module_sdk import SessionState
    ts = at_ts(at)
    try:
        state = SessionState.from_dict(session["state"])
        if module is None or ts is None or not module.PLAYS_ON_WITHOUT_A_SEAT \
                or len(active(list(session.get("participants") or []), state.metadata)) < 3:
            return {}
        return dict(module.seat_left(state, who, ts))
    except Exception:  # noqa: BLE001 - a table this client cannot read is left with the plain v2 leave
        return {}


#: What a relay that takes a leave signed with the table's step says on /health (2.1.3).
HEALTH_FLAG = "signed_leave_steps"


def signs_steps(health: Any) -> bool:
    """Whether the relay with this /health answer takes a v2 leave. A client signs a v2 leave only for such a relay: a
    2.1.2 relay verifies the v1 payload alone and would refuse it."""
    return isinstance(health, dict) and health.get(HEALTH_FLAG) is True


def _is_step(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _signed_leave_ok(sid: str, stable: str, at: str, pl: dict[str, Any], signature: Any, key: Any) -> tuple[bool, bool]:
    """`(good, v2)`: whether `signature` is the player's over this leave's v2 payload (a logged `running` leave: the step
    is signed) or its v1 one."""
    from emporia import identity, wire
    at_key = identity.signing_key_for(key, at)
    if not at_key:
        return False, False
    if pl.get("running") is True and _is_step(pl.get("step")):
        return identity.verify(wire.signed_session_leave_v2_payload(sid, stable, at, pl["step"], pl.get("mark")),
                               signature or "", at_key), True
    return identity.verify(wire.signed_session_leave_payload(sid, stable, at), signature or "", at_key), False


def _place_problem(log: list[dict[str, Any]], entry: dict[str, Any], step: int) -> str:
    """Why a v2 leave's signed step is not its place in the signed log, or "": the moves before it are signed with
    their steps (a leave moves no step), so the step is the one after the last move before it and the one the next move
    after it was signed at."""
    moves = [e for e in log if isinstance(e, dict) and not e.get("genesis")]
    at = next((i for i, e in enumerate(moves) if e is entry), None)
    if at is None:
        return ""
    before = next((e for e in reversed(moves[:at]) if not is_leave(e) and _is_step(e.get("step_number"))), None)
    after = next((e for e in moves[at + 1:] if not is_leave(e) and _is_step(e.get("step_number"))), None)
    if step != (before["step_number"] + 1 if before else 0):
        return f"it signs step {step}, and the move before it in the log leaves the table at another step"
    if after is not None and after["step_number"] != step:
        return f"it signs step {step}, and the move after it in the log was signed at step {after['step_number']}"
    return ""


def _renamed_log(session: dict[str, Any], entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from emporia import beacon_game
    players, named = set(session.get("participants") or []), beacon_game.seats_by_stable_id(session)
    return [{**e, "sender": named[str(e.get("stable_id"))]}
            if e.get("sender") not in players and str(e.get("stable_id") or "") in named else e for e in entries]


def _state_before(module: Any, session: dict[str, Any], prefix: list[dict[str, Any]],
                  marks: dict[str, dict[str, Any]], step: int) -> Any:
    """The table's state as the signed log leaves it before a leave: the module's own `state_at_leave` when it has one
    (a game whose moves carry their own times), else the log replayed through the rules from the start on the stored
    round. None when it cannot be rebuilt."""
    from emporia import beacon_game
    from emporia.module_sdk import SessionAction
    data = (session.get("state") or {}).get("data") or {}
    meta = (session.get("state") or {}).get("metadata") or {}
    if (hook := getattr(module, "state_at_leave", None)) is not None:
                hook(data, meta, [e for e in prefix if not not_a_move(e)], marks, step)
    state = beacon_game.replay_start(module, session)
    final = data.get("rand") or {}
    if state is not None and not getattr(module, "REPLAY_WITH_RAND", False) and final.get("beacon_sig") \
            and not (state.data.get("rand") or {}).get("beacon_sig"):
        state = module.with_beacon(state, final.get("round"), final["beacon_sig"])
    if state is None:
        return None
    player = replaying(module, list(session.get("participants") or []))
    for e in prefix:
        if is_confirm(e):
            continue
        try:
            state = player.apply_action(state, SessionAction(agent_id=e.get("sender", ""),
                                                             action_type=e.get("action", ""),
                                                             payload=e.get("payload", {}))).new_state
        except Exception:  # noqa: BLE001 - a log that cannot be replayed gives no state to recompute a mark on
            return None
    return state


def _mark_findings(session: dict[str, Any], log: list[dict[str, Any]], signed_v2: dict[str, dict[str, Any]],
                   v1: set[str]) -> list[tuple[str, str, str]]:
    """The findings about the marks `metadata.left` holds: each mark is the relay's word until the module's own
    `seat_left` on the table as the signed log leaves it before the seat's leave, at the step and the time the leave
    signed, gives the same, to the letter (no window: the rules read the signed time, so nothing is left to the relay's
    clock). A mark the leave itself signs (`mark`) must be the same. A stored mark that differs FAILs; a seat of a game
    that plays on whose leave is not v2 (the step is unsigned, so its place in the log is the relay's word) or whose state cannot be rebuilt is "unchecked": its mark
    decides the result. A forfeit's mark is the signed step alone."""
    from emporia.module_sdk import MODULE_REGISTRY, InteractionModule, load_bundled_modules
    out: list[tuple[str, str, str]] = []
    stored = left_of((session.get("state") or {}).get("metadata"))
    players = list(session.get("participants") or [])
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(session.get("module_type"))
    module = cls() if cls is not None else None
    entries = _renamed_log(session, [e for e in log if isinstance(e, dict) and not e.get("genesis")])
    gone: dict[str, dict[str, Any]] = {}
    for i, e in enumerate(entries):
        if not is_leave(e):
            continue
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        who = str(pl.get("agent_id") or "")
        mark = stored.get(who)
        if mark is None or who in gone:
            continue
        plays_on = (module is not None and len(active(players, {KEY: gone})) >= 3
                    and bool(module.PLAYS_ON_WITHOUT_A_SEAT))
        if who in v1 or who not in signed_v2:
            if plays_on and (len(mark) > 1 or type(module).seat_left is not InteractionModule.seat_left):
                out.append(("leave_mark", "unchecked", f"{who}'s leave signs no step (a client before 2.1.3), so the "
                                                       "mark that puts the seat out of the game is the relay's word"))
            gone[who] = mark
            continue
        step = signed_v2[who]["step"]
        want = {"step": step}
        if plays_on:
            state = _state_before(module, session, entries[:i], gone, step)
            ts = at_ts(pl.get("at"))
            if state is None or ts is None:
                out.append(("leave_mark", "unchecked", f"{who}'s mark cannot be rebuilt from the signed log"))
                gone[who] = mark
                continue
            try:
                want = {"step": step, **module.seat_left(state, who, ts)}
            except Exception:  # noqa: BLE001 - a rule that cannot run on the rebuilt state gives no mark to compare
                out.append(("leave_mark", "unchecked", f"{who}'s mark cannot be recomputed from the signed log"))
                gone[who] = mark
                continue
        if "mark" in pl and {"step": step, **pl["mark"]} != want:
            out.append(("leave_mark", "fail", f"{who}'s leave signs the mark {pl['mark']}, and the rules give "
                                              f"{ {k: v for k, v in want.items() if k != 'step'} } at the step and "
                                              "time it signed"))
        elif mark != want:
            out.append(("leave_mark", "fail", f"the record's mark for {who}'s leave is {mark}, and the signed leave "
                                              f"and the signed log give {want}"))
        else:
            out.append(("leave_mark", "ok", f"{who}'s mark is what its signed leave gives"))
        gone[who] = mark
    return out


def check_leaves(session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                 seats: dict[str, str], declared: dict[str, Any] | None) -> list[tuple[str, str, str]]:
    """The findings `(check, status, detail)` about the seats that left a running table. A relay fact in `metadata`
    is nobody's word until the seat's own signed leave backs it: every seat in `metadata.left` must have a leave
    entry whose signature is its player's, every leave entry must be shown in `metadata.left`, and a forfeit
    (`outcome_type` "forfeit", or `forfeited_by`) must be one a signed leave of the losing seat caused and must name
    the winner the rules give. `seats`: stable id -> seat. A leave must be later than its seat's signed join (a leave
    signed at a waiting table, then joined again, is not a forfeit of the table that started), a v2 leave's signed step
    must be its place in the log, and every field of a mark in `metadata.left` is recomputed from the signed leave
    (`_mark_findings`). Nothing is found for a table nobody left."""
    from emporia import wire
    sid = session["session_id"]
    meta = (session.get("state") or {}).get("metadata") or {}
    stored = left_of(meta)
    joins = (session.get("creation") or {}).get("joins") or {}
    out: list[tuple[str, str, str]] = []
    signed: dict[str, int] = {}
    v2: dict[str, dict[str, Any]] = {}
    v1: set[str] = set()
    for i, e in enumerate(leave_entries(log)):
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        who, stable, at = str(pl.get("agent_id") or ""), str(pl.get("stable_id") or ""), str(pl.get("at") or "")
        if seats.get(stable) != who or who not in (session.get("participants") or []):
            out.append(("leave_signature", "fail", f"leave entry {i}: {who or 'an unnamed seat'} is not the player "
                                                   "its stable id names at this table"))
            continue
        key = public_keys.get(who)
        if not key:
            out.append(("leave_signature", "unchecked", f"leave entry {i}: no public key for {who}"))
            signed[who] = i
            continue
        good, is_v2 = _signed_leave_ok(sid, stable, at, pl, e.get("signature", ""), key)
        out.append(("leave_signature", "ok" if good else "fail",
                    f"leave entry {i} ({who}): " + ("signed by its player" if good else
                                                    "signature does not match what was logged")))
        if not good:
            continue
        signed[who] = i
        joined = wire.when_of(str((joins.get(who) or {}).get("at") or ""))
        left_at = wire.when_of(at)
        if joined is None:
            out.append(("leave_time", "unchecked", f"{who}'s leave: the record carries no signed join to place it "
                                                   "after, so it is not shown that it was not signed at a waiting table"))
        elif left_at is None or left_at <= joined:
            out.append(("leave_time", "fail", f"{who}'s leave is signed at {at}, not later than the join that seated "
                                              "it: a leave of a table that was still waiting, not of this one"))
        if is_v2:
            if why := _place_problem(log, e, pl["step"]):
                out.append(("leave_step", "fail", f"{who}'s signed leave: {why}"))
            else:
                v2[who] = pl
        else:
            v1.add(who)
    for who in stored:
        if who not in signed:
            out.append(("leave_signature", "fail", f"the record says {who} left the table, and its log holds no leave "
                                                   "signed by that player"))
    for who in signed:
        if who not in stored:
            out.append(("leave_signature", "fail", f"the log holds {who}'s signed leave and the record does not show "
                                                   "the seat out"))
    out.extend(_mark_findings(session, log, v2, v1))
    for end in [x for x in (declared, meta.get("clock_end")) if isinstance(x, dict)]:
        loser = end.get("forfeited_by")
        if end.get("outcome_type") != "forfeit" and not loser:
            continue
        if loser not in signed or loser not in stored:
            out.append(("leave_signature", "fail", f"the result is a forfeit by {loser or 'a seat it does not name'} "
                                                   "and the log holds no leave signed by that player"))
            continue
        before = {k: v for k, v in stored.items() if k != loser}
        want = forfeit_outcome(list(session.get("participants") or []), {KEY: before}, loser)
        if (want.get("winner"), want.get("outcome_type")) != (end.get("winner"), end.get("outcome_type")):
            out.append(("leave_signature", "fail", f"the forfeit names {end.get('winner') or 'a draw'}; the seats "
                                                   f"left in the game give {want.get('winner') or 'a draw'}"))
    return out


class replaying:
    """A module as a replay of the signed log reads it: a leave entry is applied as the relay applied it (`seat_left`,
    the seat marked in `metadata`, the table over when the rules or a forfeit say so); every other move is the module's
    own. `replaying.of(module, session, log)` is the module itself for a table nobody left."""

    def __init__(self, module: Any, participants: list[str]) -> None:
        self._module = module
        self._participants = list(participants)

    @classmethod
    def of(cls, module: Any, session: dict[str, Any], log: list[dict[str, Any]]):
        meta = (session.get("state") or {}).get("metadata") or {}
        return cls(module, session.get("participants") or []) if (left_of(meta) or leave_entries(log)) else module

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module, name)

    @property
    def REPLAY_ACTIONS(self) -> tuple[str, ...]:
        base = getattr(self._module, "REPLAY_ACTIONS", None) or self._module.CHECKED_ACTIONS
        return (*base, LEAVE)

    def apply_action(self, state: Any, action: Any):
        from datetime import datetime

        from emporia.module_sdk import SessionResult, SessionState
        m = self._module
        if action.action_type != LEAVE:
            return m.apply_action(state, action)
        who = str((action.payload or {}).get("agent_id") or "")
        if who not in self._participants or who in left_of(state.metadata):
            raise ValueError(f"{who or 'a seat'} cannot leave: it is not at the table or is out already")
        plays_on = len(active(self._participants, state.metadata)) >= 3 and m.PLAYS_ON_WITHOUT_A_SEAT
        try:
            now_ts = datetime.fromisoformat(str(action.payload.get("at"))).timestamp()
        except ValueError:
            now_ts = 0.0
        mark = {"step": state.step_number, **(m.seat_left(state, who, now_ts) if plays_on else {})}
        marked = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                              metadata=with_left(state.metadata, who, mark))
        if plays_on:
            over, outcome = m.is_terminal(marked)
        else:
            over, outcome = True, forfeit_outcome(self._participants, state.metadata, who)
        return SessionResult(success=True, new_state=marked, artifacts={"result": outcome} if over else None)

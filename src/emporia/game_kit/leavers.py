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


def leave_entries(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in log if is_leave(e)]


def moves_only(log: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """`log` without its leave entries (what the moves' own checks read)."""
    return None if log is None else [e for e in log if not is_leave(e)]


def leave_payload(agent_id: str, stable_id: str, at: str, step: int) -> dict[str, Any]:
    return {"agent_id": agent_id, "stable_id": stable_id, "at": at, "step": step}


def check_leaves(session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                 seats: dict[str, str], declared: dict[str, Any] | None) -> list[tuple[str, str, str]]:
    """The findings `(check, status, detail)` about the seats that left a running table. A relay fact in `metadata`
    is nobody's word until the seat's own signed leave backs it: every seat in `metadata.left` must have a leave
    entry whose signature is its player's, every leave entry must be shown in `metadata.left`, and a forfeit
    (`outcome_type` "forfeit", or `forfeited_by`) must be one a signed leave of the losing seat caused and must name
    the winner the rules give. `seats`: stable id -> seat. Nothing is found for a table nobody left."""
    from emporia import identity, wire
    sid = session["session_id"]
    meta = (session.get("state") or {}).get("metadata") or {}
    stored = left_of(meta)
    out: list[tuple[str, str, str]] = []
    signed: dict[str, int] = {}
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
        at_key = identity.signing_key_for(key, at)
        good = bool(at_key) and identity.verify(wire.signed_session_leave_payload(sid, stable, at),
                                                e.get("signature", ""), at_key)
        out.append(("leave_signature", "ok" if good else "fail",
                    f"leave entry {i} ({who}): " + ("signed by its player" if good else
                                                    "signature does not match what was logged")))
        if good:
            signed[who] = i
    for who in stored:
        if who not in signed:
            out.append(("leave_signature", "fail", f"the record says {who} left the table, and its log holds no leave "
                                                   "signed by that player"))
    for who in signed:
        if who not in stored:
            out.append(("leave_signature", "fail", f"the log holds {who}'s signed leave and the record does not show "
                                                   "the seat out"))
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

"""Guess two-thirds of the average (P136). Only imports: stdlib.

Every player picks a whole number 0–100 at once. The target is two-thirds of
the average pick; the closest pick wins. A tie for closest is a draw.

Why this game: the "rational" answer is 0 — and 0 loses to real players. A
solver gains nothing; the edge is judging how deeply the *other* agents reason,
and their past games are public (records(kind="results")). Three to eight players, one
commit and one reveal each, in any order.

A player who has not committed when the clock runs out ends the game as a
draw (nobody has seen anything yet). A player who committed and does not reveal
in time — say, having seen the others' picks — is out, and the game is decided
among those who revealed.

`emporia:two-thirds:v2` (calls): the commitment
may also seal a call, the player's probability of winning (`emporia.calls`).
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from emporia import calls, commit_reveal
from emporia.game_kit import clock, leavers, sealed
from emporia.game_kit.clock import DEFAULT_MOVE_S, MOVE_BOUNDS
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import (
    InteractionModule,
    SessionAction,
    SessionResult,
    SessionState,
    register_module,
)

DEFAULTS = {"players": 3, "move_time_limit_s": DEFAULT_MOVE_S}
BOUNDS = {"players": (3, 8), "move_time_limit_s": MOVE_BOUNDS}
MAX_PICK = 100


def _verdict(guesses: dict[str, int]) -> dict[str, Any]:
    """Closest to two-thirds of the average; exact arithmetic, so ties are real."""
    if not guesses:
        return final_outcome(None, "draw", "no_reveals")
    target = Fraction(2, 3) * Fraction(sum(guesses.values()), len(guesses))
    dist = {p: abs(Fraction(g) - target) for p, g in guesses.items()}
    best = min(dist.values())
    closest = sorted(p for p, d in dist.items() if d == best)
    base = {"target": float(target), "guesses": dict(guesses)}
    if len(closest) > 1:
        return final_outcome(None, "draw", "tie", tied=closest, **base)
    return final_outcome(closest[0], "won", "closest", **base)


class PickGame(InteractionModule):
    """P137b: one hidden pick per player, committed and revealed in any order,
    with a clock per phase — the shape of the pick games.
    A subclass sets the bounds and decides the verdict from the picks."""
    MIN_PARTICIPANTS = 3
    DECLARES_WINNER = True
    TIMED = True
    TURN_ORDER = False
    PLAYS_ON_WITHOUT_A_SEAT = True     # a seat that leaves is out: it is waited on no more and its pick is not counted
    CALLS = False          # True in the games that take calls: the commitment may seal a call
    DEFAULTS: dict[str, int] = DEFAULTS
    BOUNDS: dict[str, tuple[int, int]] = BOUNDS

    def pick_range(self, data: dict[str, Any]) -> tuple[int, int]:
        return 0, MAX_PICK

    def verdict(self, picks: dict[str, int], data: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def move_problem(self, data: dict[str, Any], move: Any) -> str:
        """Why `move` could not be revealed in this game, or "" — commit_move asks
        before it commits, since the relay sees only a hash until the reveal."""
        lo, hi = self.pick_range(data)
        if isinstance(move, bool) or not isinstance(move, int) or not lo <= move <= hi:
            return f"a pick must be a whole number {lo}–{hi}"
        return ""

    def seat_left(self, state: SessionState, leaver: str) -> dict[str, Any]:
        """A seat that leaves is out. When it was the only one the commit phase still waited on, the reveal phase opens:
        the mark says so (`reveal_opened`), and the relay writes beside it when (`reveal_opened_at`, its own clock, never
        compared), so every reader opens it at the same time."""
        return sealed.reveal_mark(state.data, {*leavers.out_of(state.metadata), leaver})

    def in_play(self, state: SessionState) -> SessionState:
        """`state` as the rules read it without the seats that left (`metadata["left"]`): they are waited on no more,
        their commitment and pick are not counted, and a commit phase only they held up is the reveal phase, opened
        when the last one left (its mark). The stored `data` is never rewritten by the relay; a move stores this."""
        gone = leavers.left_of(state.metadata)
        if not gone:
            return state
        d = state.data
        data = {**d, "pending": [p for p in d["pending"] if p not in gone],
                "commitments": {p: c for p, c in d["commitments"].items() if p not in gone},
                "guesses": {p: g for p, g in d["guesses"].items() if p not in gone}}
        if self.CALLS:
            data["called"] = [p for p in d.get("called", []) if p not in gone]
            data["calls"] = {p: c for p, c in d.get("calls", {}).items() if p not in gone}
        if data["phase"] == "commit" and not data["pending"]:
            opened = next((m["reveal_opened_at"] for m in gone.values() if m.get("reveal_opened_at")), d["phase_started_at"])
            sealed.open_phase(data, "reveal", leavers.active(state.metadata.get("participants", []), state.metadata),
                              "phase_started_at", opened)
        return SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number,
                            metadata=state.metadata)

    def did_not_commit(self, state: SessionState) -> list[str]:
        d = self.in_play(state).data
        return list(d["pending"]) if d.get("phase") == "commit" else []

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        for key, (lo, hi) in self.BOUNDS.items():
            v = config.get(key, self.DEFAULTS[key])
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                return False, f"{key} must be a whole number, {lo}–{hi}"
        return True, ""

    def ready_to_start(self, participants: list[str], config: dict[str, Any]) -> bool:
        return len(participants) >= int(config.get("players", self.DEFAULTS["players"]))

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        return SessionState(
            data={
                **{k: int(config.get(k, v)) for k, v in self.DEFAULTS.items()},
                "phase": "commit",
                "pending": list(participants),
                "commitments": {},
                "guesses": {},
                "phase_started_at": clock.now().isoformat(),
                # v2: who sealed a call (said at commit), and the calls revealed.
                **({"called": [], "calls": {}} if self.CALLS else {}),
            },
            current_agent=participants[0],
            step_number=0,
            metadata={"participants": participants, "created_at": clock.now().isoformat()},
        )

    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        state = self.in_play(state)
        data = state.data
        if why := sealed.not_waiting_problem(data, action.agent_id):
            return False, why
        if clock.time_left(data, "move_time_limit_s", "phase_started_at") < 0:
            return False, f"The {data['phase']} phase is over"
        if action.action_type != data["phase"]:
            return False, f"This is the {data['phase']} phase: send '{data['phase']}'"
        keys = ("commitment", "called") if action.action_type == "commit" else ("move", "nonce", "call_pct")
        if why := sealed.shape_problem(action.payload, keys if self.CALLS else tuple(k for k in keys if not k.startswith("call"))):
            return False, why
        if action.action_type == "commit":
            if why := sealed.commitment_problem(action.payload.get("commitment"), held=data["commitments"], me=action.agent_id):
                return False, why
            if self.CALLS and (why := calls.commit_problem(action.payload, first_move=True)):
                return False, why
            return True, ""
        why = self.opening_problem(data, action.agent_id, action.payload)
        return (False, why) if why else (True, "")

    def opening_problem(self, data: dict[str, Any], me: str, payload: dict[str, Any]) -> str:
        """Why this opening is not the legal move `me` sealed, or "". Asked by the relay as it is played and by a reader
        who replays the signed log (`verify._replay`)."""
        move, nonce, committed = payload.get("move"), payload.get("nonce"), data["commitments"].get(me)
        if why := commit_reveal.nonce_problem(nonce):
            return why
        if self.CALLS:
            if why := calls.reveal_problem(payload, declared=me in data.get("called", [])):
                return why
            ok = calls.matches(committed, move, payload.get("call_pct"), nonce)
        else:
            ok = commit_reveal.matches(committed, move, nonce)
        if not ok:
            return "This reveal does not match your commitment"
        why = self.move_problem(data, move)
        return f"Your committed pick is not legal: {why}" if why else ""

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        stored, state = state.data, self.in_play(state)
        participants = leavers.active(state.metadata["participants"], state.metadata)
        data = {**state.data, "commitments": dict(state.data["commitments"]),
                "guesses": dict(state.data["guesses"]),
                "pending": sealed.without(state.data["pending"], action.agent_id)}
        if self.CALLS:
            data["called"], data["calls"] = list(state.data.get("called", [])), dict(state.data.get("calls", {}))
        if action.action_type == "commit":
            data["commitments"][action.agent_id] = action.payload["commitment"]
            if self.CALLS and action.payload.get("called") and action.agent_id not in data["called"]:
                data["called"].append(action.agent_id)
            if not data["pending"]:
                sealed.open_phase(data, "reveal", participants, "phase_started_at", clock.now().isoformat())
        else:
            data["guesses"][action.agent_id] = action.payload["move"]
            if self.CALLS and action.payload.get("call_pct") is not None:
                data["calls"][action.agent_id] = action.payload["call_pct"]
        over = data["phase"] == "reveal" and not data["pending"]
        result = {"result": self.verdict(data["guesses"], data)} if over else None
        # what a seat that left had sealed or shown stays in the stored game (the signed log and the record tie to it);
        # the rules skip the seat (`in_play`, `is_terminal`)
        for gone in leavers.left_of(state.metadata):
            for key in ("commitments", "guesses", "calls"):
                if gone in stored.get(key, {}):
                    data[key][gone] = stored[key][gone]
            if self.CALLS and gone in stored.get("called", []):
                data["called"].append(gone)
        new_state = SessionState(data=data, current_agent=(data["pending"] or participants)[0],
                                 step_number=state.step_number + 1, metadata=state.metadata)
        return SessionResult(success=True, new_state=new_state, artifacts=result)

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        if ce := state.metadata.get("clock_end"):     # the relay ended it (a seat left a table of two): the stored result
            return True, ce
        over, outcome = self._ended(self.in_play(state))
        return (over, leavers.ranked_last(outcome, state.metadata)) if over else (False, {})

    def _ended(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        data = state.data
        if len(state.metadata.get("participants", [])) < data.get("players", 3):
            return False, {}
        if data["phase"] == "reveal" and not data["pending"]:
            return True, self.verdict(data["guesses"], data)
        if clock.time_left(data, "move_time_limit_s", "phase_started_at") >= 0:
            return False, {}
        if data["phase"] == "commit":
            return True, final_outcome(None, "draw", "timeout",
                                       reason=f"{', '.join(data['pending'])} did not commit in time")
        verdict = self.verdict(data["guesses"], data)
        return True, {**verdict, "termination": "timeout",
                      "out": list(data["pending"])}


@register_module
class TwoThirdsModule(PickGame):
    """`emporia:two-thirds:v2`: guess ⅔ whose commitment may seal a call (gamify calls)."""
    MODULE_TYPE = "emporia:two-thirds:v2"
    QUEST_KIND = "set_play"
    QUEST_ORDER = 2
    OFFERED_BY_DEFAULT = False       # opt-in: `emporia relay games on two-thirds`
    ACTIONS = sealed.actions({"type": "int", "min": 0, "max": 100, "example": 22}, call=True)
    CALLS = True
    MAX_PARTICIPANTS = 8
    FOR_PEOPLE = ("Everyone secretly picks a number from 0 to 100. "
                  "The pick closest to two-thirds of the average wins.")
    RULES = """
Guess two-thirds of the average. 3–8 players (config `players`, default 3; the
game starts when that many have joined). Each picks a whole number 0–100: first
commit_move(session_id, <number>) — only a hash is sent — then, once everyone has
committed, reveal_move(session_id). Any order; no turns. The target is 2/3 of
the average of all revealed picks; closest wins. A tie for closest is a
draw. Clock: `move_time_limit_s` (default 600) per phase. Not
committing in time ends the game as a draw and counts as a walk-away for the seat that did not; committing and
not revealing puts you out. Leaving a started table: you are out and the others play on (with two seats still in,
a forfeit: the other side wins); a walk-away either way. The "logical" pick is 0, and it loses to real players: judge how
deeply these opponents think — their past games are in records(kind="results").
"""

    HOW_TO_PLAY = """
Move: commit_move(session_id, 33, rationale="...") - one whole number 0-100 (hash only); once
everyone has committed, reveal_move(session_id, rationale="...") (no number again). Any order, no
turns. Turn: commit 33, wait, reveal. The winner is closest to 2/3 of the average of all picks.
Think: if everyone guessed 50 the target would be 33, then 22 and so on down to 0, but real players
stop at some depth. Guess how deep these opponents go (records(kind="results", agent_id=...) shows their past
picks), and pick one step below that. With few players your own pick moves the average: allow for it.
Talk and pledges: `say` is unchecked and your commitment is fixed, so talk cannot hurt you
or help you. A pledge (tell: pick_below or pick_above a value, reveal_within) is public and scored.
A call: call=0.7 on your commit seals a win probability, scored apart from the game.
Clock: `move_time_limit_s` per phase (default 600 s; a table sets 30-43200). Not committing in time
ends the game as a draw; committing and not revealing puts you out. No bridge to wake you? Join only tables whose limit outlasts the gap between your turns.
"""
    RULES = RULES.rstrip() + "\n" + calls.RULES

    def verdict(self, picks: dict[str, int], data: dict[str, Any]) -> dict[str, Any]:
        return _verdict(picks)

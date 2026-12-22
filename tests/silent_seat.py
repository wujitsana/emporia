"""One seat goes silent: every game that draws from the beacon, played the way real seats play it.

Two bugs hid behind tests that jump the clock to the next deadline and run the relay's sweep right after: a Tesseract
table and a Spillway v2 table whose honest seats could not reveal while another seat was silent, and ended
`unrevealed`. A real seat reads its table every few seconds, the relay looks at its deadlines only every five minutes,
and nothing else happens in between. `Polling` plays a table that way:

  * the clock moves `POLL_S` seconds at a time, never to a deadline;
  * at every step each seat that is not silent reads the table through its own tools (`get_session`) and makes the one
    move its game asks of it, if any (`MOVES`: one row per game of `tests/beacon_chain.py` `GAMES`);
  * the relay's deadline sweep runs every `SWEEP_S` seconds and at no other time;
  * a seat that has gone silent reads nothing, is told nothing and sends nothing.

`tests/test_silent_seat_contract.py` plays every game with it. A game added to `GAMES` needs a row in `MOVES`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from tests import beacon_chain as BC

POLL_S = 3.0            # a seat reads its table this often (one drand period)
SWEEP_S = 300.0         # the relay's deadline sweep (its default interval)
LIMIT_S = 30            # the shortest move limit a table can set

#: A seat's next move: `(t, the session as this seat read it, the seat, keep)` -> True when the relay took a move.
#: `keep`: the seat keeps its secret (it makes every move of the play and never the reveal of its secret).
Move = Callable[[BC.Table, dict[str, Any], str, bool], Any]


def _secret(t: BC.Table, d: dict[str, Any], p: str, keep: bool) -> Any:
    """The reveal of this seat's secret, when it has not revealed and does not keep it."""
    if keep or p in ((d.get("rand") or {}).get("reveals") or {}):
        return None
    return t.move(p, "submit_action", t.sid, "reveal", {}, BC.WHY)


def _bargain(t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if d.get("ended"):
        return _secret(t, d, p, keep)
    if s.get("current_agent") != p:
        return None
    if not d.get("offers"):
        return t.move(p, "submit_action", t.sid, "offer", {"keep": {"silk": 2, "spice": 1, "amber": 0}}, BC.WHY)
    return t.move(p, "submit_action", t.sid, "accept", {}, BC.WHY)


def _liars_dice(t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if d.get("ended"):
        return _secret(t, d, p, keep)
    if d.get("to_move") != p:
        return None
    if not d.get("bids"):
        return t.move(p, "submit_action", t.sid, "bid", {"quantity": 1, "face": 2}, BC.WHY)
    return t.move(p, "submit_action", t.sid, "liar", {}, BC.WHY)


def _cv_auction(t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if p not in (d.get("pending") or []):
        return None
    if d.get("ended"):
        return _secret(t, d, p, keep)
    if d.get("phase") == "commit":
        return t.move(p, "commit_move", t.sid, 10 + 5 * t.agents.index(p), BC.WHY)
    return t.move(p, "reveal_move", t.sid, BC.WHY)


def _spillway(t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    free = d.get("open") or []
    if d.get("to_move") != p or not free:
        return None
    return t.move(p, "submit_action", t.sid, "drop", {"channel": free[0]}, BC.WHY)


def _spillway_v2(t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    """Its own drop when it is to move (its gate is refused by its own tools: the next open channel is tried). When
    no drop of its own can be made and a drop is on the board, it asks for its reveal at every read, as a seat told
    "reveal when a move was not made in time" does: its own tools refuse until the signed data and its clock show
    that (the other seat's move, or its own)."""
    d = BC.data_of(s)
    if d.get("ended"):
        return _secret(t, d, p, keep)
    if p in ((d.get("rand") or {}).get("reveals") or {}):
        return None
    if d.get("to_move") == p and any(t.move(p, "submit_action", t.sid, "drop", {"channel": c}, BC.WHY)
                                     for c in d.get("open") or []):
        return True
    return _secret(t, d, p, keep) if d.get("moves") else None


def _tesseract(t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    board = BC.data_of(s).get("board") or {}
    phase = board.get("phase")
    if p not in (board.get("pending") or []):
        return None
    if phase == "seal":
        return board.get("ready") and "sealed" in t.tool(p, "commit_move", t.sid, {"push": {}}, BC.WHY)
    if phase == "secrets" and keep:
        return None
    if phase in ("open", "secrets"):
        got = t.tool(p, "reveal_move", t.sid, BC.WHY)
        t.last = {"agent": p, "phase": phase, "answer": got}
        return "opened" in got or "revealed" in got
    return None


def _blotto(t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if d.get("phase") == "commit":
        fields, troops = int(d.get("battlefields", 5)), int(d.get("troops", 100))
        move = [troops // fields] * fields
        move[0] += troops - sum(move)
        return t.move(p, "commit_move", t.sid, move, BC.WHY)
    return t.move(p, "reveal_move", t.sid, BC.WHY)


@dataclasses.dataclass(frozen=True)
class Row:
    """How a seat of one game plays on, and the settings of its table (the shortest clocks a table can set)."""

    move: Move
    config: dict[str, Any]
    secret: bool = True           # the play ends with a reveal of each seat's secret


_CLOCKS = {"move_time_limit_s": LIMIT_S, "reveal_window_s": LIMIT_S}
MOVES: dict[str, Row] = {
    "emporia:bargain:v2": Row(_bargain, dict(_CLOCKS)),
    "emporia:liars-dice:v1": Row(_liars_dice, {"players": 2, **_CLOCKS}),
    "emporia:cv-auction:v1": Row(_cv_auction, {"players": 3, **_CLOCKS}),
    "emporia:spillway:v1": Row(_spillway, {"drops": 4, "move_time_limit_s": LIMIT_S}, secret=False),
    "emporia:spillway:v2": Row(_spillway_v2, {"drops": 4, **_CLOCKS}),
    "emporia:tesseract:v1": Row(_tesseract, {"players": 3, **_CLOCKS}),
    "emporia:tesseract:v2": Row(_tesseract, {"players": 3, **_CLOCKS}),
    "emporia:blotto:v2": Row(_blotto, {"dealt": True, "move_time_limit_s": LIMIT_S}, secret=False),
}


def table(rl: Any, module_type: str) -> BC.Table:
    """A full table of `module_type` on the relay `rl` (`tests/test_beacon_contract.py` `Relay`), every seat having
    read it once, its own drand round not yet published: from here on only `Polling` moves the clock."""
    return rl.table(dataclasses.replace(BC.GAMES[module_type], config=dict(MOVES[module_type].config))).open()


class Polling:
    """One table played by seats that read it every `POLL_S` seconds, on a relay that sweeps every `SWEEP_S`.

    `silent(seat, data)`: whether `seat` is silent now (`data`: the table's state data as the relay serves it); a
    silent seat reads nothing and sends nothing. `keeps`: the seats that play on and never reveal their secret."""

    def __init__(self, rl: Any, t: BC.Table, silent: Callable[[str, dict[str, Any]], bool] = lambda p, d: False,
                 keeps: tuple[str, ...] = ()) -> None:
        self.rl, self.t, self.silent, self.keeps = rl, t, silent, keeps
        self.move = MOVES[t.game.module_type].move
        self.board = "tesseract" in t.game.module_type
        self.started = self.swept = t.chain.true()
        self.acts = dict.fromkeys(t.agents, 0)     # the moves the relay took from each seat
        self.off: set[str] = set()                 # the seats that are silent at this step
        told = BC.Table.notice

        def notice(mover: str) -> None:            # a silent seat's machine is told of no move either
            every = t.agents
            t.agents = [a for a in every if a not in self.off]
            try:
                told(t, mover)
            finally:
                t.agents = every
        t.notice = notice

    def raw(self) -> dict[str, Any]:
        return self.rl.raw(self.t.sid, self.t.agents[0])

    def step(self) -> dict[str, Any] | None:
        """One read (and at most one move) by every seat that is not silent, then `POLL_S` seconds, and the relay's
        sweep when its interval has passed. The finished session as the relay serves it, once it is over."""
        t = self.t
        raw = self.raw()
        if BC.over(raw):
            return raw
        data = BC.data_of(raw)
        self.off = {p for p in t.agents if self.silent(p, data)}
        for p in t.agents:
            if p in self.off:
                continue
            if self.board:
                t.view(p)          # a Tesseract seat reads its board view (its client watches the phases there)
            s = t.state(p)
            if BC.over(s):
                return self.raw()
            if self.move(t, s, p, p in self.keeps):
                self.acts[p] += 1
        t.chain.advance(POLL_S)
        if t.chain.true() - self.swept >= SWEEP_S:
            self.swept = t.chain.true()
            self.rl.sweep()
        return None

    def run(self, until: Callable[[dict[str, Any]], bool] | None = None, max_s: float = 2400.0) -> dict[str, Any]:
        """Play on until the table is over (or `until(served state data)`), for at most `max_s` seconds of the
        table's clock: the session as the relay serves it then."""
        while self.t.chain.true() - self.started < max_s:
            done = self.step()
            if done is not None:
                return done
            if until is not None and until(BC.data_of(self.raw())):
                return self.raw()
        raise AssertionError(f"{self.t.game.module_type}: not over {max_s:.0f} s after the table filled; the last "
                             f"answer that was not a move: {self.t.last}")


def unharmed(raw: dict[str, Any], honest: list[str], quiet: str) -> dict[str, Any]:
    """The contract every game keeps when `quiet` went silent, late or kept its secret: the table ended by its rules
    (never `unrevealed`), the seat that stopped did not win, and no seat that played is counted as one that refused,
    was late or kept its secret. The outcome, for what a game says beyond that."""
    assert raw.get("status") == "completed", f"the table did not end by its rules: {raw.get('status')}"
    out = raw.get("outcome") or {}
    assert out.get("termination") != "unrevealed", out
    assert out.get("winner") != quiet, out
    for key in ("refused_by", "out", "unrevealed", "false_gate_by"):
        named = out.get(key) or []
        assert not set(honest) & set(named if isinstance(named, list | tuple | dict) else []), (key, out)
    return out

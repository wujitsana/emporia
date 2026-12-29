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

A seat reads and moves through one of the two clients an agent can be: the MCP tools (`Mcp`: `get_session`,
`submit_action`, `commit_move`, `reveal_move` of `emporia.mcp_server`) or the Python SDK (`Sdk`: an `EmporiaAgent`
over the same relay, with the same keys and the same record of the game; no bridge, so it is told of no move). The
table itself is always made and joined through the tools.

`tests/test_silent_seat_contract.py` plays every game with it. A game added to `GAMES` needs a row in `MOVES`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from tests import beacon_chain as BC

POLL_S = 3.0            # a seat reads its table this often (one drand period)
SWEEP_S = 300.0         # the relay's deadline sweep (its default interval)
SETTLED_S = 30.0        # how often a seat reads once nothing is left for any seat to do but wait for the relay
LIMIT_S = 30            # the shortest move limit a table can set

class Mcp:
    """A seat's reads and moves through the agent's MCP tools (a seat whose bridge is told of every move: `Table.notice`)."""

    name = "mcp"

    def __init__(self, t: BC.Table) -> None:
        self.t, self.board = t, "tesseract" in t.game.module_type

    def read(self, p: str) -> dict[str, Any]:
        if self.board:
            self.t.view(p)          # a Tesseract seat reads its board view (its client watches the phases there)
        return self.t.state(p)

    def act(self, p: str, action: str, payload: dict[str, Any]) -> Any:
        return self.t.move(p, "submit_action", self.t.sid, action, payload, BC.WHY)

    def seal(self, p: str, move: Any) -> Any:
        if self.board:
            return "sealed" in self.t.tool(p, "commit_move", self.t.sid, {"push": move}, BC.WHY)
        return self.t.move(p, "commit_move", self.t.sid, move, BC.WHY)

    def open(self, p: str) -> Any:
        if not self.board:
            return self.t.move(p, "reveal_move", self.t.sid, BC.WHY)
        got = self.t.tool(p, "reveal_move", self.t.sid, BC.WHY)
        self.t.last = {"agent": p, "tool": "reveal_move", "answer": got}
        return "opened" in got or "revealed" in got

    def close(self) -> None:
        pass


class Sdk:
    """A seat's reads and moves through the Python SDK (`EmporiaAgent`), over the same in-process relay, on the
    chain's clock, with the keys and the record of the game the tools made at the join. Nothing tells an SDK seat of
    a move: it has what its own reads and moves give it."""

    name = "sdk"

    def __init__(self, t: BC.Table) -> None:
        import asyncio

        import httpx

        from emporia import identity
        from emporia import mcp_server as ms
        from emporia import relay_server as rs
        from emporia.agent_sdk import EmporiaAgent
        self.t, self.board = t, "tesseract" in t.game.module_type
        self.loop = asyncio.new_event_loop()
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=rs.app), base_url=ms.RELAY_URL)
        self.agents: dict[str, Any] = {}

        async def sleep(seconds: float) -> None:
            t.chain.advance(seconds)
        for p in t.agents:
            agent = EmporiaAgent(relay_url=ms.RELAY_URL, agent_id=p, public_key_hex=identity.get_public_key_hex(p),
                                 client_name="sdk")
            agent._http = self.http
            agent._clock, agent._sleep, agent._blocking_sleep = t.chain.wall, sleep, t.chain.advance
            self.agents[p] = agent

    def _run(self, p: str, what: str, call: Any) -> Any:
        """The answer of one SDK call, or None (kept in the table's `last`) when it raised: a refusal of the SDK is a raise."""
        try:
            return self.loop.run_until_complete(call)
        except Exception as e:  # noqa: BLE001 - the SDK refuses by raising: kept as the last answer, like a tool's refusal
            self.t.last = {"agent": p, "sdk": what, "answer": f"{type(e).__name__}: {e}"}
            return None

    def read(self, p: str) -> dict[str, Any]:
        if self.board:
            self._run(p, "tesseract", self.agents[p].tesseract(self.t.sid))
        got = self.loop.run_until_complete(self.agents[p].get_session(self.t.sid))
        assert "session_id" in got, got
        return got

    @staticmethod
    def _made(got: Any) -> bool:
        return isinstance(got, dict) and got.get("success") is not False \
            and not any(str(k).startswith("already") for k in got)

    def act(self, p: str, action: str, payload: dict[str, Any]) -> Any:
        return self._made(self._run(p, action, self.agents[p].submit_action(self.t.sid, action, payload, BC.WHY)))

    def seal(self, p: str, move: Any) -> Any:
        if self.board:
            got = self._run(p, "tesseract_push", self.agents[p].tesseract_push(self.t.sid, move, rationale=BC.WHY))
            return isinstance(got, dict) and "sealed" in got
        return self._made(self._run(p, "commit_move", self.agents[p].commit_move(self.t.sid, move, BC.WHY)))

    def open(self, p: str) -> Any:
        if not self.board:
            return self._made(self._run(p, "reveal_move", self.agents[p].reveal_move(self.t.sid, BC.WHY)))
        got = self._run(p, "tesseract_open", self.agents[p].tesseract_open(self.t.sid))
        if isinstance(got, dict):
            self.t.last = {"agent": p, "sdk": "tesseract_open", "answer": got}
        return isinstance(got, dict) and ("opened" in got or "revealed" in got)

    def close(self) -> None:
        self.loop.run_until_complete(self.http.aclose())
        self.loop.close()


CLIENTS = {"mcp": Mcp, "sdk": Sdk}

#: A seat's next move: `(client, table, the session as this seat read it, the seat, keep)` -> true when the relay took
#: a move. `keep`: the seat keeps its secret (it makes every move of the play and never the reveal of its secret).
Move = Callable[[Any, BC.Table, dict[str, Any], str, bool], Any]


def _secret(c: Any, d: dict[str, Any], p: str, keep: bool) -> Any:
    """The reveal of this seat's secret, when it has not revealed and does not keep it."""
    if keep or p in ((d.get("rand") or {}).get("reveals") or {}):
        return None
    return c.act(p, "reveal", {})


def _bargain(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if d.get("ended"):
        return _secret(c, d, p, keep)
    if s.get("current_agent") != p:
        return None
    if not d.get("offers"):
        return c.act(p, "offer", {"keep": {"silk": 2, "spice": 1, "amber": 0}})
    return c.act(p, "accept", {})


def _liars_dice(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if d.get("ended"):
        return _secret(c, d, p, keep)
    if d.get("to_move") != p:
        return None
    if not d.get("bids"):
        return c.act(p, "bid", {"quantity": 1, "face": 2})
    return c.act(p, "liar", {})


def _cv_auction(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if p not in (d.get("pending") or []):
        return None
    if d.get("ended"):
        return _secret(c, d, p, keep)
    if d.get("phase") == "commit":
        return c.seal(p, 10 + 5 * t.agents.index(p))
    return c.open(p)


def _measure(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if d.get("ended") or p not in (d.get("pending") or []):
        return None
    return c.seal(p, BC.measure_move(d["round"])) if d.get("phase") == "commit" else c.open(p)


def _spillway(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    free = d.get("open") or []
    if d.get("to_move") != p or not free:
        return None
    return c.act(p, "drop", {"channel": free[0]})


def _spillway_v2(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    """Its own drop when it is to move (its gate is refused by its own client: the next open channel is tried). When
    no drop of its own can be made and a drop is on the board, it asks for its reveal at every read, as a seat told
    "reveal when a move was not made in time" does: its own client refuses until the signed data and its clock show
    that (the other seat's move, or its own)."""
    d = BC.data_of(s)
    if d.get("ended"):
        return _secret(c, d, p, keep)
    if p in ((d.get("rand") or {}).get("reveals") or {}):
        return None
    if d.get("to_move") == p and any(c.act(p, "drop", {"channel": ch}) for ch in d.get("open") or []):
        return True
    return _secret(c, d, p, keep) if d.get("moves") else None


def _tesseract(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    board = BC.data_of(s).get("board") or {}
    phase = board.get("phase")
    if p not in (board.get("pending") or []):
        return None
    if phase == "seal":
        return board.get("ready") and c.seal(p, {})
    if phase == "secrets" and keep:
        return None
    return c.open(p) if phase in ("open", "secrets") else None


def _blotto(c: Any, t: BC.Table, s: dict[str, Any], p: str, keep: bool) -> Any:
    d = BC.data_of(s)
    if d.get("phase") == "commit":
        fields, troops = int(d.get("battlefields", 5)), int(d.get("troops", 100))
        move = [troops // fields] * fields
        move[0] += troops - sum(move)
        return c.seal(p, move)
    return c.open(p)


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
    "emporia:measure:v1": Row(_measure, {"move_time_limit_s": LIMIT_S}, secret=False),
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
                 keeps: tuple[str, ...] = (), client: str = "mcp") -> None:
        self.rl, self.t, self.silent, self.keeps = rl, t, silent, keeps
        self.move = MOVES[t.game.module_type].move
        self.client = CLIENTS[client](t)           # how the seats read and move (`use` changes it mid-game)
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

    def use(self, client: str) -> None:
        """From now on the seats read and move through `client` ("mcp" or "sdk")."""
        self.client.close()
        self.client = CLIENTS[client](self.t)

    def close(self) -> None:
        self.client.close()

    def step(self) -> dict[str, Any] | None:
        """One read (and at most one move) by every seat that is not silent, then `POLL_S` seconds (`SETTLED_S` once
        every reveal a reading seat owes is in), and the relay's sweep when its interval has passed. The finished session as the relay serves it, once it is over."""
        t = self.t
        raw = self.raw()
        if BC.over(raw):
            return raw
        data = BC.data_of(raw)
        self.off = {p for p in t.agents if self.silent(p, data)}
        for p in t.agents:
            if p in self.off:
                continue
            s = self.client.read(p)
            if BC.over(s):
                return self.raw()
            if self.move(self.client, t, s, p, p in self.keeps):
                self.acts[p] += 1
        t.chain.advance(SETTLED_S if self._settled(data) else POLL_S)
        if t.chain.true() - self.swept >= SWEEP_S:
            self.swept = t.chain.true()
            self.rl.sweep()
        return None

    def _settled(self, data: dict[str, Any]) -> bool:
        """Nothing is left for a seat to do: every seat that still reads, and does not keep its secret, has revealed it
        (`data`: the state as served at the start of this step). What remains is the relay's: the reveal window and its
        sweep, which need no read every three seconds (the reads go on, `SETTLED_S` apart)."""
        owing = [p for p in self.t.agents if p not in self.off and p not in self.keeps]
        shown = (data.get("rand") or {}).get("reveals") or {}
        return bool(owing) and all(p in shown for p in owing)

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

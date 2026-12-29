"""Every `your_turn` notice is a paid model turn. A seat is told once, when there is something it can do; it is reminded once,
half its clock after that, only if it has not acted; a notice whose step has passed is never handed over.

Found live 12-25/27 (sess_2e8a377c21c7 and others): 66 of 131 game turns did nothing. A Tesseract v2 round runs its whole clock and
its seats were told after five minutes that it was their turn; a Spillway v2 seat at 120 s a move got its reminder with its notice.

The first part plays whole tables on the test beacon: the relay's own timers run on an event loop whose clock is the beacon's.
The second part is the agent's side: what the adapter's hold drops, the words of a reminder, and of a move that comes early."""
# ruff: noqa: F811
from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from collections import Counter
from types import SimpleNamespace

import pytest
from conftest import fake_beacon_sig
from tests.helpers.plugin import load_plugin_module

from emporia import beacon, beacon_clock, rand, rand_game, relay_state
from emporia import relay_server as rs
from emporia import tesseract_client as TC
from emporia.game_kit import leavers
from emporia.module_sdk import MODULE_REGISTRY, SessionState, get_interaction_module
from emporia.modules import tesseract as T
from emporia.plugins.platforms.emporia.bridge import notice_line
from emporia.plugins.platforms.emporia.tunnel import missed_turn_frames
from emporia.routes import beacon as beacon_route
from emporia.routes import sessions, whats_next
from emporia.routes.sessions import sweeps
from tests import beacon_chain as BC
from tests.test_beacon_contract import Relay, relay  # noqa: F401  (the fixture)

tf = load_plugin_module("turn_flight", "emporia_turn_flight_wakes")
cap = load_plugin_module("turn_cap", "emporia_turn_cap_wakes")

TESSERACT = dataclasses.replace(BC.GAMES[T.GAME_ID_V2], config={"players": 3, "move_time_limit_s": 300})
SPILLWAY = dataclasses.replace(BC.GAMES["emporia:spillway:v2"], config={"drops": 4, "move_time_limit_s": 120})
WATCHES = ("_TURN_WAIT", "_CLOCK_WATCH", "_ROUND_WATCH", "_REMINDERS")


# ── the relay's timers on the beacon's clock ─────────────────────────────────────────────────────────────────

class ChainLoop(asyncio.SelectorEventLoop):
    """An event loop whose time is the test beacon's: with nothing ready, the clock moves to the next timer."""

    def __init__(self, chain: BC.BeaconChain) -> None:
        self.chain = chain
        super().__init__()
        self._clock_resolution = 1e-3
        ready = self._selector.select

        def select(timeout=None):
            assert timeout is not None, "nothing is left to wait for"
            if timeout > 0:
                chain.advance(timeout + 0.25)       # a little past it, as every read of the chain's clock is
            return ready(0)
        self._selector.select = select

    def time(self) -> float:
        return self.chain.true()


class Parked:
    """A timer set while a request ran (on the test client's loop): it starts when the clock runs next."""

    def __init__(self, coro) -> None:
        self.coro, self.callbacks, self.gone = coro, [], False

    def cancel(self) -> None:
        self.gone = True
        self.coro.close()

    def done(self) -> bool:
        return self.gone

    def add_done_callback(self, fn) -> None:
        self.callbacks.append(fn)


class Timers:
    def __init__(self, chain: BC.BeaconChain, monkeypatch) -> None:
        self.chain, self.loop = chain, ChainLoop(chain)
        self.parked: list[Parked] = []
        self.heard: list[SimpleNamespace] = []
        self.monkeypatch = monkeypatch
        send = rs.broadcast_to_agent

        async def hear(agent, frame, *args, **kwargs):
            if frame.get("type") == "your_turn":
                self.heard.append(SimpleNamespace(agent=agent, frame=frame, at=chain.true(),
                                                  reminder=bool(frame.get("reminder"))))
            return await send(agent, frame, *args, **kwargs)

        async def inline(fn, *args, **kwargs):
            return fn(*args, **kwargs)
        monkeypatch.setattr(rs, "broadcast_to_agent", hear)
        # In every module of the package: the loop's clock moves whenever nothing is ready, so a check left to a thread (a slow
        # machine takes seconds for one) would see minutes go by, and the tries run out, before its answer came.
        monkeypatch.setattr(sessions, "run_in_threadpool", inline)
        self.fetched: Counter = Counter()        # round -> how often the relay's own timers asked drand for it
        fetch = beacon.fetch

        def counted(round_no, *args, **kwargs):
            if self.loop.is_running():
                self.fetched[round_no] += 1
            return fetch(round_no, *args, **kwargs)
        monkeypatch.setattr(beacon, "fetch", counted)
        monkeypatch.setattr(sessions, "_schedule", self.schedule)

    def schedule(self, coro):
        try:
            here = asyncio.get_running_loop() is self.loop
        except RuntimeError:
            here = False
        if here:
            return self.loop.create_task(coro)
        self.parked.append(Parked(coro))
        return self.parked[-1]

    def _start(self) -> None:
        todo, self.parked = [p for p in self.parked if not p.gone], []
        for p in todo:
            task = self.loop.create_task(p.coro)
            for name in WATCHES:                      # the relay's registry holds the running timer
                watch = getattr(sessions, name)
                for key in [k for k, v in watch.items() if v is p]:
                    watch[key] = task
            for fn in p.callbacks:
                task.add_done_callback(fn)

    def until(self, when: float) -> list[SimpleNamespace]:
        """Run the relay's timers until `when`; the turn notices sent meanwhile."""
        before = len(self.heard)

        async def go():
            self._start()
            await asyncio.sleep(max(0.0, when - self.chain.true()))
        self.loop.run_until_complete(go())
        return self.heard[before:]

    def _stop(self) -> None:
        async def go():
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.loop.run_until_complete(go())
        for p in self.parked:
            if not p.gone:
                p.cancel()
        self.parked = []

    def restart(self) -> None:
        """The relay stops (every timer and every word kept in memory is gone) and starts again."""
        from emporia import restart_grace
        self._stop()
        for name in (*WATCHES, "_CLOCK_TOLD", "_ATTEMPTED"):
            getattr(sessions, name).clear()
        self.monkeypatch.setattr(restart_grace, "STARTED_AT", self.chain.true())
        self.monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset())
        sweeps.rearm_timers()

    def close(self) -> None:
        self._stop()
        self.loop.close()


def _without_the_pairing(chain: BC.BeaconChain) -> None:
    """The chain signs and checks with `fake_beacon_sig`: these tests are about when the relay asks, and one real check takes
    a second and more on a busy machine. Everything around it (what is published, the caches, the clock's proof) is as it was."""
    def verify(round_no, sig_hex) -> bool:
        true = sig_hex == fake_beacon_sig(round_no)
        if true:
            beacon_clock.note(round_no)
        return true
    chain.sig, chain._real_verify = fake_beacon_sig, verify


@pytest.fixture
def timers(request, relay, monkeypatch):
    if not request.node.get_closest_marker("real_beacon"):
        _without_the_pairing(relay.chain)
    kept = Timers(relay.chain, monkeypatch)
    yield kept
    kept.close()


def _table(relay: Relay, game: BC.Game) -> BC.Table:
    """A started table, without what these tests do not look at: the closed-table confirmation, and the reads every
    other seat makes after each move (most of the requests of a game)."""
    t = relay.table(game)
    t.confirms, t.notice = False, lambda mover: None
    return t.open()


def _who(notices) -> Counter:
    return Counter((n.agent, n.reminder) for n in notices)


def _flow(sid: str, chain) -> dict:
    return T.flow(rand_game.session_data(rs.load_session(sid)), chain.true())


def _unread(agent: str, sid: str) -> int:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND is_read = 0 AND event_type = 'your_turn' "
                            "AND json_extract(payload_json, '$.session_id') = ?", (agent, sid)).fetchone()[0]


# ── Tesseract v2: a round runs its whole clock ───────────────────────────────────────────────────────────────

def _seal(t: BC.Table, agents) -> None:
    for a in agents:
        got = t.tool(a, "commit_move", t.sid, {"push": {}}, BC.WHY)
        assert "sealed" in got, got


def _round_one_played(relay: Relay, timers: Timers) -> tuple[BC.Table, float]:
    """A table whose three seats sealed and opened round 1 at once. Returns it and the time round 2 opens."""
    t = _table(relay, TESSERACT)
    opening = timers.until(rand.round_time(t.round()) + 40)
    assert _who(opening) == {(a, False): 1 for a in t.agents}, "the opening: each seat once"
    before = len(timers.heard)
    _seal(t, t.agents)
    for a in t.agents:
        got = t.tool(a, "reveal_move", t.sid, BC.WHY)
        assert "opened" in got, got
    assert _who(timers.heard[before:]) == {(a, False): 1 for a in t.agents}, "the open phase, once each; no seat for another's move"
    fl = _flow(t.sid, relay.chain)
    assert (fl["phase"], fl["epoch"]) == ("seal", 2) and fl["opens_at"] > relay.chain.true() + 400, fl
    return t, fl["opens_at"]


def _asked_once(timers: Timers) -> None:
    assert timers.fetched and set(timers.fetched.values()) == {1}, \
        f"a round is fetched and its signature checked once, however many timers wait for it: {timers.fetched}"


def test_a_tesseract_round_wakes_each_seat_once_and_reminds_only_the_seat_that_has_not_sealed(relay, timers):
    t, opens = _round_one_played(relay, timers)
    assert timers.until(opens - 5) == [], "nothing can be done before the round opens: no model turn"
    told = timers.until(opens + 40)
    assert _who(told) == {(a, False): 1 for a in t.agents} and all(n.at >= opens for n in told), told
    before = len(timers.heard)
    _seal(t, t.agents[:2])
    assert timers.heard[before:] == [], "the third seat was told when the round opened: a seal hands it nothing"
    late = timers.until(opens + 285)
    assert _who(late) == {(t.agents[2], True): 1}, "one reminder, for the seat the round still waits on"
    assert 140 <= late[0].at - told[0].at <= 160, "half the clock after it was told"
    assert "attempted" not in late[0].frame
    _asked_once(timers)


def test_a_relay_that_restarts_while_a_round_waits_tells_each_seat_once(fresh_relay_db, relay, timers):
    t, opens = _round_one_played(relay, timers)
    timers.until(opens - 200)
    timers.restart()
    assert timers.until(opens - 5) == []
    assert _who(timers.until(opens + 40)) == {(a, False): 1 for a in t.agents}
    timers.restart()                                           # and again, with the turn told and nobody reminded yet
    _seal(t, t.agents[:2])
    assert _who(timers.until(opens + 220)) == {(t.agents[2], True): 1}, "not told twice; its reminder is not lost"
    timers.restart()
    assert timers.until(opens + 285) == [], "told and reminded: nothing more to say"


def test_a_late_beacon_is_waited_for_and_then_tells_each_seat_once(relay, timers):
    t, opens = _round_one_played(relay, timers)
    relay.chain.withhold(rand.round_at(opens + 1), until=opens + 60)
    assert timers.until(opens + 58) == [], "the draw is late: there is still nothing to do"
    told = [n for n in timers.until(opens + 260) if not n.reminder]
    assert _who(told) == {(a, False): 1 for a in t.agents} and all(n.at >= opens + 60 for n in told), told
    assert timers.fetched[rand.round_at(opens + 1)] <= 8, "a miss is remembered: 2 s for ten seconds, then a minute"


# ── Spillway v2 at 120 s a move ──────────────────────────────────────────────────────────────────────────────

def test_a_spillway_game_at_120_s_wakes_the_mover_once_a_turn(relay, timers):
    t = _table(relay, SPILLWAY)
    chain, moves = relay.chain, 0
    chain_next, since = rand.round_time(t.round()) + 41, 0
    while True:
        timers.until(chain_next)
        heard = timers.heard[since:]              # since the last move: on a slow machine the turn opens while it is still landing
        d = BC.data_of(t.state())
        if d.get("ended"):
            break
        first, again = [n for n in heard if not n.reminder], [n for n in heard if n.reminder]
        assert [n.agent for n in first] == [d["to_move"]], (moves, heard)     # it takes about 40 s to choose
        assert not again or (_who(again) == {(d["to_move"], True): 1} and again[0].at - first[0].at >= 50), (moves, heard)
        since = len(timers.heard)
        assert t.step() is True, t.last
        moves += 1
        if BC.data_of(rs.load_session(t.sid)).get("ended"):                   # the last move: both seats owe their reveal now
            assert _unread(d["to_move"], t.sid) == 1 and timers.heard[-1].frame.get("reveal") is True
            break
        assert _unread(d["to_move"], t.sid) == 0, \
            f"move {moves} made: its notice is read, a bridge that reconnects is not handed it"
        chain_next = chain.true() + 100                                       # the gate's draw is about 60 s on
    assert moves >= 4
    _asked_once(timers)


@pytest.mark.real_beacon          # (this one with the real signature check)
def test_a_spillway_seat_that_does_not_move_is_told_and_reminded_once_each(relay, timers):
    t = _table(relay, SPILLWAY)
    drawn = rand.round_time(t.round())
    heard = timers.until(drawn + 110)
    mover = BC.data_of(t.state())["to_move"]
    assert [(n.agent, n.reminder) for n in heard] == [(mover, False), (mover, True)], heard
    assert 50 <= heard[1].at - heard[0].at <= 62, "half the clock from the moment it could move"


def test_a_round_many_wait_for_is_fetched_and_checked_once(beacon_chain, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    asked, rnd = [], beacon_chain.round()

    def fetch(round_no, *args, **kwargs):
        asked.append(round_no)
        time.sleep(0.2)                 # the others arrive while this one is out
        return "ab" * 48
    monkeypatch.setattr(beacon, "fetch", fetch)
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(beacon_route.signature, [rnd] * 8))
    assert got == ["ab" * 48] * 8 and asked == [rnd]


def test_telling_the_next_seat_inside_a_move_fetches_nothing(relay, timers, monkeypatch):
    """A slow beacon host would otherwise hold the mover's own answer; the table's wait fetches after the move."""
    from emporia.module_sdk import SessionState
    from emporia.routes.sessions import reminders
    drawn = relay.chain.round()

    class Draws:
        USES_RAND = True

        @staticmethod
        def beacon_round(state):
            return None if state.data.get("sig") else drawn

        @staticmethod
        def with_beacon(state, rnd, sig):
            state.data["sig"] = sig
            return state
    asked, kept = [], {}
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: asked.append(rnd) or "ab" * 48)
    monkeypatch.setattr(beacon_route, "cached", kept.get)
    s = {"state": SessionState(data={}, current_agent="a", step_number=1, metadata={}).to_dict()}
    assert "sig" not in asyncio.run(reminders._read_now(Draws, SID, s)).data and asked == []
    kept[drawn] = "ab" * 48
    assert asyncio.run(reminders._read_now(Draws, SID, s)).data["sig"] == "ab" * 48 and asked == []


# ── every game: a seat that can move was told, once ──────────────────────────────────────────────────────────

def _step_two_thirds(t: BC.Table, s: dict) -> bool | None:
    d = BC.data_of(s)
    me = d["pending"][0]
    return t.move(me, "commit_move", t.sid, 50, BC.WHY) if d["phase"] == "commit" else t.move(me, "reveal_move", t.sid, BC.WHY)


def _step_tesseract(t: BC.Table, s: dict) -> bool | None:
    """The next seat the round waits on, and it alone (the shared driver asks every seat, most of them for nothing)."""
    fl = _flow(t.sid, t.chain)
    if fl["opens_at"] > t.chain.true():
        return None
    if fl["phase"] == "seal":
        return t.move(fl["pending"][0], "commit_move", t.sid, {"push": {}}, BC.WHY)
    return t.move(fl["pending"][0], "reveal_move", t.sid, BC.WHY)


def _seats(module_type: str, seats: int, **config) -> BC.Game:
    return dataclasses.replace(BC.GAMES[module_type], seats=seats, config=config)


CLOCK = {"move_time_limit_s": 300}
AUCTION = _seats("emporia:cv-auction:v1", 3, players=3, **CLOCK)
DICE = _seats("emporia:liars-dice:v1", 3, players=3, **CLOCK)
TABLES = {g.module_type: g for g in (
    AUCTION, DICE, SPILLWAY, dataclasses.replace(TESSERACT, step=_step_tesseract),
    dataclasses.replace(_seats(T.GAME_ID, 3, players=3, **CLOCK), step=_step_tesseract), _seats("emporia:bargain:v2", 2, **CLOCK),
    _seats("emporia:spillway:v1", 2, drops=4, **CLOCK), _seats("emporia:blotto:v2", 2, **CLOCK),
    _seats("emporia:measure:v1", 2, **CLOCK),
    BC.Game("emporia:two-thirds:v2", 3, dict(CLOCK), _step_two_thirds, lambda t, a: {}, commits=False, everyone_moves=True))}


def test_every_timed_game_of_the_relay_is_in_the_table():
    own = {k for k, m in MODULE_REGISTRY.items() if m.TIMED and m.__module__.startswith("emporia.")}
    assert own - {"emporia:service:v1"} == set(TABLES), "a game played against a clock has a row here"


class Watched:
    """A table whose every move is followed by the question: was each seat that can move told, once, since it last did?"""

    def __init__(self, relay: Relay, timers: Timers, game: BC.Game) -> None:
        self.timers, self.chain, self.acted = timers, relay.chain, Counter()
        self.t = _table(relay, game)
        self.module = get_interaction_module(game.module_type)
        self._tool, self.t.tool = self.t.tool, self.tool

    def stored(self) -> dict:
        return rs.load_session(self.t.sid)

    def tool(self, agent, name, *args, **kwargs):
        heard, step = len(self.timers.heard), self.stored()["step_number"]
        got = self._tool(agent, name, *args, **kwargs)
        now = self.stored()["step_number"]
        if now != step:
            self.acted[agent] = heard
            assert got.get("step_number") == now, f"{name} answers with the step it led to: {got}"
        return got

    def can_move(self) -> list[str]:
        """Who owes an act now, by the game's own rules (its first draw read, stored or not)."""
        s = self.stored()
        if s["status"] != "active":
            return []
        st = asyncio.run(sessions._with_beacon(self.module, self.t.sid, SessionState.from_dict(s["state"])))
        d, gone = rand_game.ruled(st.data, st.metadata), leavers.out_of(st.metadata)
        if d.get("ended"):
            who = BC._unrevealed(self.t, d)
        elif self.module.HAS_CLOCK_PHASE:
            who = T.flow(d, self.chain.true())["pending"]
        elif self.module.first_to_move(d) is not None:
            who = self.module.first_to_move(d)
        else:
            who = d["pending"] if "pending" in d and not self.module.TURN_ORDER else [s["current_agent"]]
        return [a for a in who if a not in gone]

    def check(self, point: str) -> None:
        sid, wait = self.t.sid, sessions._TURN_WAIT.get(self.t.sid)
        armed = wait is not None and not wait.done()
        for a in self.can_move():
            since = [n for n in self.timers.heard[self.acted[a]:] if n.agent == a]
            told = sum(not n.reminder for n in since)
            if self.module.TURN_ORDER and a not in self.acted and a == self.t.agents[0]:
                told += 1                                      # the start notice names the first mover
            assert told == 1 or (told == 0 and armed), f"{point}: {a} can move, told {told} times, armed: {armed}"
            assert not told or (sid, a) in sessions._REMINDERS or any(n.reminder for n in since), f"{point}: {a} has no reminder"

    def first_move(self) -> None:
        """The first seat moves the moment the first draw is out, before the relay's own timer looks."""
        if self.t.game.commits:
            self.chain.to_round(self.t.round())
        for _ in range(12):
            if self.t.step():
                return
            self.chain.advance(1)
        raise AssertionError(self.t.last)

    def play(self, moves: int, after) -> None:
        idle = 0
        while moves and idle < 40:
            done = self.t.step()
            if done is False:
                return
            if done:
                moves -= 1
                after()
            else:
                idle += 1
                self.timers.until(self.chain.true() + 60)
        assert not moves, self.t.last


@pytest.mark.parametrize("module_type", sorted(TABLES))
def test_a_seat_that_can_move_was_told_once(fresh_relay_db, relay, timers, module_type):
    """At the opening, after each move, and after a restart of the relay that follows every second one."""
    w = Watched(relay, timers, TABLES[module_type])
    w.check("the opening")

    def after() -> None:
        w.check(f"step {w.stored()['step_number']}")
        if w.stored()["step_number"] % 2 == 0:
            timers.restart()
        timers.until(relay.chain.true() + 2)
        w.check(f"some time after step {w.stored()['step_number']}")
    w.first_move()
    after()
    w.play(5, after)


@pytest.mark.parametrize("module_type", sorted(k for k, g in TABLES.items() if g.seats > 2))
def test_a_leave_keeps_every_seat_that_can_move_told_once(fresh_relay_db, relay, timers, module_type):
    w = Watched(relay, timers, TABLES[module_type])
    w.first_move()
    timers.until(relay.chain.true() + 2)
    leaver = w.can_move()[0]
    assert w.t.tool(leaver, "leave_session", w.t.sid)["success"] is True
    assert w.can_move() and leaver not in w.can_move()
    w.check("the leave")
    timers.restart()
    timers.until(relay.chain.true() + 2)
    w.check("a restart after the leave")


@pytest.mark.parametrize("game", [AUCTION, TESSERACT], ids=lambda g: g.module_type)
def test_the_first_seat_moving_before_the_opening_notice_leaves_the_others_told_and_reminded(relay, timers, game):
    """`session_started` woke seat A, whose tool moves the moment the round is out: the opening notice (a second later) then
    found a move made and told nobody, and the move took the seats still pending for told."""
    w = Watched(relay, timers, game)
    w.first_move()
    first, = w.acted
    rest = [a for a in w.t.agents if a != first]
    heard = [*timers.heard, *timers.until(relay.chain.true() + 200)]
    assert _who({id(n): n for n in heard}.values()) == {(a, r): 1 for a in rest for r in (False, True)}


@pytest.mark.parametrize("dies", [False, True], ids=["relay up", "relay stops before it tells"])
def test_the_next_bidder_is_told_when_the_one_to_bid_leaves(fresh_relay_db, relay, timers, monkeypatch, dies):
    w = Watched(relay, timers, DICE)
    w.first_move()
    second, = w.can_move()
    third, = set(w.t.agents) - set(w.acted) - {second}
    relay.chain.advance(20)
    before = len(timers.heard)
    if dies:
        async def nothing(*_a, **_k) -> None:
            raise RuntimeError("the relay stops here")
        with monkeypatch.context() as m:
            m.setattr(rs, "broadcast_to_session", nothing)
            w.t.tool(second, "leave_session", w.t.sid)
        assert leavers.out_of(w.stored()["state"]["metadata"]) == [second] and len(timers.heard) == before
        timers.restart()
        timers.until(relay.chain.true() + 2)
    else:
        assert w.t.tool(second, "leave_session", w.t.sid)["success"] is True
    assert _who(timers.heard[before:]) == {(third, False): 1}
    due = [a for a in w.t.agents if whats_next.waiting_on(a, w.stored(), relay.chain.true())]
    assert due == [third], "what_next names the same seat"
    assert _who(timers.until(relay.chain.true() + 200)) == {(third, True): 1}


# ── the agent's side ─────────────────────────────────────────────────────────────────────────────────────────

SID = "sess_aaaaaaaaaaaa"


@pytest.fixture
def moves(monkeypatch):
    monkeypatch.setattr(tf, "_moves", type(tf._moves)())


def _notice(i: str, step=None, frame="your_turn", topic=f"session:{SID}") -> dict:
    return {"id": i, "frame_type": frame, "topic": topic, "text": "x", "clock_left_s": 300,
            **({"step": step} if step is not None else {})}


def _hold(live: list[bool], tmp_path):
    return tf.Hold(lambda: live[0], clock=lambda: 1000.0, start_grace_s=0,
                   played=lambda n: tf.already_played(tmp_path, "me", n))


def _landed(step: int, **more) -> str:
    return json.dumps({"result": json.dumps({"success": True, "step_number": step, **more})})


def test_a_reminder_held_behind_the_turn_that_made_the_move_is_dropped(tmp_path, moves):
    live = [True]
    h = _hold(live, tmp_path)
    assert h.offer(_notice("reminder", step=3)) is False
    tf.note_move(tmp_path, "submit_action", {"session_id": SID}, _landed(4))
    live[0] = False
    assert h.due() == [] and h.pending == 0 and h.dropped_stale == 1
    assert h.offer(_notice("late", step=3)) is False, "one that arrives after the move, too"
    assert h.offer(_notice("next", step=5)) is True, "the next turn is told"


@pytest.mark.parametrize("notice", [_notice("same", step=4), _notice("no step"), _notice("other", 1, topic="session:sess_b"),
                                    _notice("visited", 1, topic=f"session:{SID}@relay.example"),
                                    _notice("reply", 1, frame="post_reply")])
def test_a_notice_that_may_still_be_due_is_never_dropped(tmp_path, moves, notice):
    tf.note_move(tmp_path, "submit_action", {"session_id": SID}, _landed(4))
    assert _hold([False], tmp_path).offer(notice) is True


@pytest.mark.parametrize("tool,args,result", [
    ("submit_action", {"session_id": SID}, json.dumps({"result": json.dumps({"success": False, "error": "refused"})})),
    ("submit_action", {"session_id": SID}, json.dumps({"result": json.dumps({"success": False, "say": _landed(99)})})),
    ("submit_action", {"session_id": SID, "agent_id": "another"}, _landed(9)),
    ("get_session", {"session_id": SID}, _landed(9)),
    ("submit_action", {"session_id": SID}, "not json"), ("submit_action", None, _landed(9)),
])
def test_only_this_agents_own_landed_move_counts(tmp_path, moves, tool, args, result):
    tf.note_move(tmp_path, tool, args, result)
    assert _hold([False], tmp_path).offer(_notice("due", step=3)) is True


def test_a_move_on_one_visited_relay_answers_no_notice_of_another(tmp_path, moves):
    tf.note_move(tmp_path, "submit_action", {"session_id": SID, "relay": "https://One.example:8443/"}, _landed(4))
    h = _hold([False], tmp_path)
    assert h.offer(_notice("other relay", 1, topic=f"session:{SID}@two.example")) is True
    assert h.offer(_notice("home", 1)) is True
    assert h.offer(_notice("same relay", 1, topic=f"session:{SID}@one.example:8443")) is False and h.dropped_stale == 1


def test_a_turn_notice_held_behind_the_end_of_its_game_is_dropped(tmp_path, moves):
    live = [True]
    h = _hold(live, tmp_path)
    h.offer(_notice("turn", step=3))
    h.offer(_notice("end", frame="session_completed"))
    live[0] = False
    assert [n["id"] for n in h.due()] == ["end"]


def test_a_bridge_that_connects_again_is_not_handed_a_turn_of_a_game_that_is_over():
    from datetime import UTC, datetime
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)

    def ev(i, kind):
        return {"inbox_id": i, "event_type": kind, "is_read": False, "created_at": now.isoformat(),
                "payload": {"type": kind, "session_id": SID, "step_number": 3}}
    assert missed_turn_frames([ev("2", "session_completed"), ev("1", "your_turn")], now=now) == []
    assert [f["inbox_id"] for f in missed_turn_frames([ev("1", "your_turn")], now=now)] == ["1"]


@pytest.mark.parametrize("extra,words", [
    ({}, "you have not moved yet"), ({"attempted": True}, "your last attempt may not have gone through"),
    ({"reveal": True}, "you have not revealed yet")])
def test_a_reminder_speaks_of_an_attempt_only_when_the_relay_saw_one(extra, words):
    line = json.loads(notice_line({"type": "your_turn", "session_id": SID, "module_type": "emporia:spillway:v2",
                                   "step_number": 3, "reminder": True, **extra}, "alice"))
    assert f"Reminder — {words}. " in line["text"] and line["step"] == 3
    assert cap.MOVE_OPENING.match(line["text"]), "the daily cap still reads it as a due move"


def test_a_move_that_comes_early_is_told_when_the_round_opens():
    board = {"epoch": 2, "opens_at": "2026-12-27T14:05:00+00:00", "need_round": 77}
    opens = 1798380300.0                                       # that time
    left, words = TC._opening(board, opens - 360)
    assert left == 360 and "round 2 opens at 14:05:00 UTC, in about 6 minutes" in words
    left, words = TC._opening(board, opens + 1)
    assert left == 0 and "has not read drand round 77 yet" in words


def test_a_round_stored_under_one_test_beacon_is_gone_for_the_next(monkeypatch):
    """Every test's clock starts at the present, so two tests can draw from one round: a stand-in signature the first
    left in the relay's cache named the wrong first mover in the second."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO beacon_rounds (round, signature, fetched_at) VALUES (7, ?, 'x')", (fake_beacon_sig(7),))
    BC.BeaconChain().install().uninstall()
    assert beacon_route.cached(7) is None

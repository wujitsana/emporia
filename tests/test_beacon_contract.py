"""The beacon contract: what every game that draws from the beacon keeps, played under the real rules.

Every test here runs on the test beacon (`tests/beacon_chain.py`): true signatures under a test key, one clock the
test moves, and the round rules as a relay and a player's machine apply them (`@pytest.mark.real_beacon`). The games
are entered and played through the agent's own tools (`emporia.mcp_server`); what a dishonest player or relay does
is sent by hand (a signed body the tools would never make) or served by a relay that lies to one player
(`LyingRelay`), never written into the database.

Each item is one test function that takes the game as a parameter, and where an item has several cases, the case:

  1. a commitment (a weights round, for a public draw) or a turn naming a published round is refused by the relay,
     also when the relay's own clock is slow and only the beacon corrects it;
  2. a void is taken before the cutoff and refused after;
  3. a set changed ahead of a seat: void before the round, STOP after, and no move is sent;
  4. a table seen open at the round, and a turn seen open at its round: STOP;
  5. a false signature, a false served draw and a false scope are each refused by the client in play;
  6. a late round holds the clocks and wakes exactly the seats waited on when it lands; a lost one ends with the
     stated void;
  7. the finished game verifies; a forged signature, a round out of its window, a changed draw and a swapped
     commitment each make `verify` and the export check fail;
  8. the same game created, joined, played and verified by the previous release's client;
  9. an act with no witness (an older client's) is refused by a relay in a game that takes none (Tesseract v2: 400) and
     taken in every other, and a client names a witness only to a relay whose /health says `witness`;
 10. what the previous release's module does with the one extra payload key a witness is (refuses it or ignores it).

A game that cannot reach a case is skipped with its reason from `CANNOT` below. A new beacon game gets a driver row
(`tests.beacon_chain.GAMES`) and either passes every case or adds its row here.
"""

from __future__ import annotations

import ast
import asyncio
import copy
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import _stable_of, make_test_commit, signed_session_body
from fastapi.testclient import TestClient

from emporia import beacon_clock, commit_reveal, identity, rand, rand_game, turn_witness, wire
from emporia import relay_server as rs
from emporia.module_sdk import MODULE_REGISTRY, InteractionModule, get_interaction_module, load_bundled_modules
from emporia.routes import sessions
from tests import beacon_chain as BC
from tests import test_n1_matrix as n1
from tests.emporia_helpers import _ASGIHttpxAdapter, _signed_action_body
from tests.test_n1_http_client import live_relay  # noqa: F401  (the fixture: this tree's relay over HTTP)

pytestmark = pytest.mark.real_beacon

ROOT = Path(__file__).resolve().parents[1]

BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
SPILLWAY, TESSERACT, BLOTTO = "emporia:spillway:v1", "emporia:tesseract:v1", "emporia:blotto:v2"
SPILLWAY2 = "emporia:spillway:v2"
SPILLWAYS = (SPILLWAY, SPILLWAY2)
TESSERACT2 = "emporia:tesseract:v2"
MEASURE = "emporia:measure:v1"

_NO_TURN = "no draw per turn: no move of this game names a round"
_NO_COMMITS = "a public draw named at creation (dealt Blotto): no player commits, so there is no set and no void"
_OWN_HAND = ("before the end the relay serves nothing drawn that a player plays on: each hand is computed on the "
             "player's own machine from its secret")
_END_READ = ("the game's end needs no round its play had not read already: the move that ends the play ends it on "
             "rounds in, or on the table's round the play itself waited on")

_NO_HOLD = ("the table's round is the players' to read and the relay reads it only to settle: until the play has ended "
            "it holds no clock and voids nothing (B-HOLD-5; tests/test_beacon_hold.py, tests/test_beacon_relay_waits.py)")

#: (item, case) -> {game: why the game cannot reach it}. Read by `_case`; a game not named must pass.
CANNOT: dict[tuple[int, str], dict[str, str]] = {
    (1, "turn"): {**dict.fromkeys((BARGAIN, DICE, AUCTION, BLOTTO, MEASURE), _NO_TURN),
                  TESSERACT2: "no seal or open names a round: each round's draw is the round after its open deadline, "
                              "fixed by the signed rules (tests/test_tesseract_v2.py)"},
    (2, ""): {BLOTTO: _NO_COMMITS},
    (3, ""): {BLOTTO: _NO_COMMITS},
    (4, "table"): {BLOTTO: _NO_COMMITS},
    (4, "turn"): {**dict.fromkeys((BARGAIN, DICE, AUCTION, BLOTTO, MEASURE), _NO_TURN),
                  SPILLWAY2: "no draw depends on when a move was taken (DRAWS.turn is None, turn_watch is None): a client has no turn to sight",
                  TESSERACT2: "a phase's deadline is a round the rules fix: once it is out the client's own flow closes the "
                              "phase (a stale 'still waiting' reads as silent seats, not an open turn), the relay refuses "
                              "the late act, and the record check fails one timed after it (tests/test_tesseract_v2.py); "
                              "a backdated one sits before or after acts the other seats witnessed (B-WITNESS-3/4)"},
    (5, "draw"): {**dict.fromkeys((BARGAIN, AUCTION), _OWN_HAND),
                  MEASURE: "every number, scale and place a player plays on is in `private`, computed on its own machine; "
                           "the served copies are for onlookers"},
    (6, "late"): dict.fromkeys((BARGAIN, AUCTION), _NO_HOLD),
    (6, "lost"): dict.fromkeys((BARGAIN, AUCTION), _NO_HOLD),
    (6, "late-end"): dict.fromkeys((BARGAIN, DICE, AUCTION, *SPILLWAYS, BLOTTO, MEASURE), _END_READ),
    (7, "commitment"): {BLOTTO: _NO_COMMITS},
    # what a 2.1.2 client cannot play on this relay, by decision (12-11): a game 2.1.3 adds, and Tesseract (v2 only by
    # default, a security break of N-1 the user accepted: v1's rounds were the relay's to choose)
    (8, ""): {MEASURE: "a game 2.1.4 adds: an older client is told to update and nothing is seated",
              SPILLWAY2: "a game 2.1.3 adds: a 2.1.2 client has no rules for it",
              TESSERACT2: "Tesseract v2 is 2.1.3's: a 2.1.2 client cannot play Tesseract on an updated relay (12-11)",
              TESSERACT: "an updated relay offers Tesseract v2 only by default, so a 2.1.2 client's v1 table is not "
                         "made (12-11)"},
}

#: (item, case, game) -> a gap found on a release and reported: the case is expected to fail until it is closed
#: (strict: a case that starts passing fails here, so the row is taken out). Empty when nothing is open.
KNOWN_GAPS: dict[tuple[int, str, str], str] = {}


def _beacon_games() -> list[str]:
    """Every registered game that commits to secrets (`USES_RAND`) or names a round at its creation."""
    load_bundled_modules()
    return sorted(t for t, m in MODULE_REGISTRY.items()
                  if getattr(m, "USES_RAND", False) or m.creation_round is not InteractionModule.creation_round)


BEACON_GAMES = _beacon_games()
each_game = pytest.mark.parametrize("module_type", BEACON_GAMES)


def _case(request, item: int, case: str, module_type: str) -> BC.Game:
    """The driver row of the game, after the skip (`CANNOT`) or the expected failure (`KNOWN_GAPS`) of this case."""
    if why := CANNOT.get((item, case), {}).get(module_type):
        pytest.skip(why)
    if gap := KNOWN_GAPS.get((item, case, module_type)):
        request.applymarker(pytest.mark.xfail(reason=gap, strict=True))
    assert module_type in BC.GAMES, f"{module_type} draws from the beacon and has no driver row in tests/beacon_chain.py"
    return BC.GAMES[module_type]


# ── the relay under test, and a relay that lies to one player ───────────────────────────────────────────────


class _Served:
    """A session answer as a lying relay sends it."""

    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body
        self.text = json.dumps(body)
        self.content = self.text.encode()

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        return None


class LyingRelay(_ASGIHttpxAdapter):
    """The tools' transport to the in-process relay. `lie(agent, change)` makes every read of a session by `agent`
    answer `change(the true session)`; `moves` counts the moves the tools sent (`POST .../action`)."""

    _SESSION = re.compile(r"/sessions/[^/?]+$")

    def __init__(self, client, base_url: str) -> None:
        super().__init__(client, base_url)
        self.moves = 0
        self._lie: tuple[str, Any] | None = None

    def lie(self, agent: str | None, change: Any = None) -> None:
        self._lie = (agent, change) if agent else None

    def get(self, url, **kwargs):
        from emporia import mcp_server as ms
        got = super().get(url, **kwargs)
        if self._lie and self._lie[0] == ms.AGENT_ID and got.status_code == 200 \
                and self._SESSION.search(str(url).split("?")[0]):
            return _Served(self._lie[1](copy.deepcopy(got.json())))
        return got

    def post(self, url, **kwargs):
        if str(url).split("?")[0].endswith("/action"):
            self.moves += 1
        return super().post(url, **kwargs)


class Wakes:
    """The notices the relay sends and the wakes it schedules, kept in place of sent and run: `run(session)` runs
    that game's wakes to their end, each sleep moving the chain's clock."""

    NAMES = ("_tell_when_open", "_tell_when_drawn", "_end_when_read")

    def __init__(self, chain: BC.BeaconChain, monkeypatch) -> None:
        self.chain = chain
        self.sent: list[tuple[str, dict[str, Any], float]] = []
        self.waiting: list[Any] = []

        async def tell(agent, frame, *args, **kwargs):
            self.sent.append((agent, frame, chain.true()))

        def schedule(coro):
            self.waiting.append(coro)
            return type("Task", (), {"cancel": lambda self: None, "done": lambda self: False,
                                     "add_done_callback": lambda self, fn: None})()
        monkeypatch.setattr(sessions.rs, "broadcast_to_agent", tell)
        monkeypatch.setattr(sessions, "_schedule", schedule)
        monkeypatch.setattr(sessions, "_REMINDERS", {})

    def run(self, session_id: str) -> None:
        async def sleep(seconds, *args, **kwargs):
            self.chain.advance(max(0.0, float(seconds)))
        real = asyncio.sleep
        for _ in range(50):
            todo, self.waiting = self.waiting, []
            mine = [c for c in todo if c.cr_code.co_name in self.NAMES
                    and c.cr_frame is not None and c.cr_frame.f_locals.get("session_id") == session_id]
            for c in todo:
                if c not in mine:
                    c.close()
            if not mine:
                return
            for c in mine:
                asyncio.sleep = sleep
                try:
                    asyncio.run(c)
                finally:
                    asyncio.sleep = real
        raise AssertionError("the game's wakes keep scheduling more wakes")

    def close(self) -> None:
        for c in self.waiting:
            c.close()
        self.waiting = []
        self.waiting = []

    def turns(self, session_id: str, since: float = 0.0) -> list[str]:
        """Who was told it is their turn in this game, from `since` (the chain's true time) on."""
        return sorted({a for a, f, at in self.sent
                       if f.get("type") == "your_turn" and f.get("session_id") == session_id and at >= since})


class Relay:
    """This tree's relay in the test process, reached by the tools through `wire` (a `LyingRelay`)."""

    def __init__(self, chain: BC.BeaconChain) -> None:
        from emporia import mcp_server as ms
        self.chain = chain
        self.client = TestClient(rs.app, client=("127.0.0.1", 51293))
        self.wire = LyingRelay(self.client, ms.RELAY_URL)
        chain.client, chain.relay_base = self.client, ms.RELAY_URL.rstrip("/")

    def _post(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        r = self.client.post(path, json=body)
        return r.status_code, r.json()

    def sweep(self) -> None:
        asyncio.run(sessions.sweep_service_deadlines())

    def table(self, game: BC.Game) -> BC.Table:
        """A table of fresh agents for `game`, not made yet (`open()` makes it through the tools)."""
        return BC.Table(self.chain, game, self._post, transport=self.wire, sweep=self.sweep).seat()

    def raw(self, sid: str, agent: str) -> dict[str, Any]:
        """The session as the relay serves it to `agent`, with none of the client's checks run."""
        r = self.client.get(f"/sessions/{sid}", headers={"x-emporia-agent-id": agent})
        assert r.status_code == 200, r.text
        return r.json()

    def act(self, sid: str, agent: str, action: str, payload: dict[str, Any], *, witness: bool = True):
        """A move signed by hand: what a player could send without the tools' checks. In a game that takes only
        witnessed acts (`WITNESS_REQUIRED`: Tesseract v2, Measure) it carries the witness a client signs, the log head the table
        shows and the round this machine's clock reads, so the case tests what it names and not the missing witness
        (`witness` False: none, the case of the missing witness)."""
        from emporia.module_sdk import get_interaction_module
        sess = self.client.get(f"/sessions/{sid}", headers={"x-emporia-agent-id": agent}).json()
        if witness and getattr(get_interaction_module(sess["module_type"]), "WITNESS_REQUIRED", False) and \
                turn_witness.KEY not in payload:
            payload = {**payload, turn_witness.KEY: {"prev": turn_witness.head_of_session(sess),
                                                     "seen": rand.round_at(beacon_clock.now())}}
        body = _signed_action_body(self.client, sid, agent, action, payload, BC.WHY)
        return self.client.post(f"/sessions/{sid}/action", json=body)

    def create(self, game: BC.Game, agent: str, offset: int):
        """A creation signed by hand whose commitment (or weights round) names the round `offset` rounds from this
        machine's clock."""
        config = dict(game.config)
        if not game.commits:
            config["weights_round"] = rand.round_at(time.time()) + offset
        body = signed_session_body(agent, {"module_type": game.module_type, "config": config})
        if game.commits:
            body["rand_commit"] = make_test_commit(wire.session_id_for(body["nonce"]), agent, 0, round_offset=offset,
                                                   module_type=game.module_type)
        return self.client.post("/sessions", json=body, headers={"x-emporia-agent-id": agent})

    def results(self, agent: str) -> str:
        return self.client.get("/results", params={"agent_id": agent}).text


@pytest.fixture
def relay(beacon_chain):
    return Relay(beacon_chain)


@pytest.fixture
def wakes(beacon_chain, monkeypatch):
    kept = Wakes(beacon_chain, monkeypatch)
    yield kept
    kept.close()


def _refused(response, words: str) -> None:
    assert response.status_code != 200, f"taken, and it should be refused: {response.text[:400]}"
    assert words in response.text, f"refused, but not for the round: {response.text[:400]}"


def _table_round(sess: dict[str, Any]) -> int:
    """The round a table's first draw comes from, read from a served session."""
    d = BC.data_of(sess)
    r = d.get("rand") or {}
    commits = r.get("commits") or ((sess.get("config") or {}).get("rand") or {}).get("commits") or {}
    if commits:
        return max(int(c["beacon_round"]) for c in commits.values())
    return int(r.get("round") or d.get("weights_round") or (sess.get("config") or {})["weights_round"])


def _rands(sess: dict[str, Any]) -> list[dict[str, Any]]:
    """Every `rand` block a served session carries (the state's and the settings')."""
    found = [BC.data_of(sess).get("rand"), (sess.get("config") or {}).get("rand")]
    return [r for r in found if isinstance(r, dict)]


def _bump(value: Any) -> bool:
    """Change the first whole number found inside `value` (a list or a dict), in place. False: none found."""
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, v in list(items):
        if isinstance(v, int | float) and not isinstance(v, bool):
            value[key] = v + 1
            return True
        if isinstance(v, dict | list) and _bump(v):
            return True
    return False


def _backward(value: Any) -> bool:
    """Reverse a list of two or more names (an order of seats), in place. False: not one."""
    if isinstance(value, list) and len(value) > 1 and all(isinstance(v, str) for v in value) and value != value[::-1]:
        value.reverse()
        return True
    return False


# ── the suite's own guards ──────────────────────────────────────────────────────────────────────────────────


def test_every_beacon_game_has_a_driver_row():
    assert BEACON_GAMES, "no beacon game is registered: the contract would test nothing"
    assert set(BEACON_GAMES) == set(BC.GAMES), "tests/beacon_chain.py GAMES names exactly the games that draw"
    for (_item, _part), games in CANNOT.items():
        assert set(games) <= set(BEACON_GAMES), "CANNOT names a game that is not a beacon game"
    for g in BC.GAMES.values():
        cls = MODULE_REGISTRY[g.module_type]
        assert g.commits == bool(getattr(cls, "USES_RAND", False))
        draws = getattr(cls, "DRAWS", None)       # a game that declares its draws says so; else its own turn_watch
        turns = draws.turn is not None if draws is not None else cls.turn_watch is not InteractionModule.turn_watch
        assert g.turn_draws == turns, g.module_type


def test_no_beacon_module_reads_a_clock_the_chain_does_not_replace():
    """The chain replaces `time.time`, `datetime.now` (and `utcnow`, `today`) and, in the two modules named in
    `MONOTONIC_SEAMS`, `time.monotonic`. A beacon module that read the time any other way would keep the real
    clock under the chain, and its rule would go untested."""
    other = {"time_ns", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "process_time", "gmtime",
             "localtime", "ctime", "asctime", "strftime"}
    found = []
    for rel in BC.BEACON_MODULES:
        path = ROOT / "src" / "emporia" / rel
        assert path.exists(), f"{rel} is gone: update BEACON_MODULES in tests/beacon_chain.py"
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "time":
                found.append(f"{rel}:{node.lineno} imports {[a.name for a in node.names]} from time (a kept "
                             "reference is not replaced)")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "time" and node.attr in other \
                        and not (node.attr == "monotonic" and rel in BC.MONOTONIC_SEAMS):
                    found.append(f"{rel}:{node.lineno} time.{node.attr}")
                if node.value.id == "date" and node.attr == "today":
                    found.append(f"{rel}:{node.lineno} date.today")
    assert not found, "a beacon module reads a clock the test chain does not replace:\n" + "\n".join(found)


def test_the_chain_signs_for_real_and_the_real_key_is_not_in_force(beacon_chain):
    from emporia import beacon
    now = beacon_chain.round()
    assert beacon.verify(now, beacon_chain.sig(now)) is True
    assert beacon.verify(now + 1, beacon_chain.sig(now)) is False, "a true signature of another round"
    assert (rand.MIN_LEAD_ROUNDS, rand.MIN_TURN_LEAD_ROUNDS) == (10, 3) and rand.RELAY_CLOCK_CHECK is True
    assert beacon_clock.ANCHOR is True
    assert abs(time.time() - beacon_chain.true()) < 1 and beacon_chain.drand(f"x/public/{now + 1}") is None


# ── 1. a published round is refused ─────────────────────────────────────────────────────────────────────────

#: A turn signed by hand for the games with a draw per turn: (who, action, payload) naming `round_no`.
def _turn_by_hand(t: BC.Table, sess: dict[str, Any], round_no: int) -> tuple[str, str, dict[str, Any]]:
    d = BC.data_of(sess)
    if t.game.module_type == SPILLWAY:
        return d["to_move"], "drop", {"channel": d["open"][0], "round": round_no}
    if t.game.module_type == SPILLWAY2:       # the gate is the mover's own: any other open channel states a legal one
        return d["to_move"], "drop", {"channel": d["open"][0], "round": round_no, "gate": d["open"][1]}
    if t.game.module_type == TESSERACT:
        seal = commit_reveal.commitment({"push": {}}, os.urandom(32).hex())
        return t.agents[0], "seal", {"commitment": seal, "round": round_no, "epoch": 1}
    raise AssertionError(f"{t.game.module_type} has a draw per turn: say here how a turn of it is signed by hand")


@each_game
@pytest.mark.parametrize("case", ["commitment", "turn", "slow clock"])
def test_1_a_round_already_published_is_refused_by_the_relay(request, relay, module_type, case):
    game, chain = _case(request, 1, case, module_type), relay.chain
    t = relay.table(game)
    if case == "commitment":
        _refused(relay.create(game, t.agents[0], -1), "too early")
        _refused(relay.create(game, t.agents[0], rand.MIN_LEAD_ROUNDS - 2), "too early")     # not out, yet too near
        taken = relay.create(game, t.agents[0], rand.CLIENT_LEAD_ROUNDS)
        assert taken.status_code == 200, f"the round the tools name is taken: {taken.text[:400]}"
    elif case == "turn":
        t.open().deal()
        sess = relay.raw(t.sid, t.agents[0])
        who, action, payload = _turn_by_hand(t, sess, rand.round_at(time.time()) - 1)
        _refused(relay.act(t.sid, who, action, payload), "too early")
        who, action, payload = _turn_by_hand(t, sess, rand.round_at(time.time()) + rand.CLIENT_TURN_LEAD_ROUNDS)
        taken = relay.act(t.sid, who, action, payload)
        assert taken.status_code == 200, f"the same turn naming a round ahead is taken: {taken.text[:400]}"
    else:
        # This relay's clock runs a minute slow. A round 12 rounds ahead of it was published 8 rounds ago.
        chain.lag = 60.0
        beacon_clock.reset()
        near = rand.MIN_LEAD_ROUNDS + 2
        before = relay.create(game, t.agents[0], near)
        assert before.status_code == 200 or "relay's clock" in before.text, \
            f"with nothing proven yet the slow clock is all the relay has: {before.text[:400]}"
        assert beacon_clock.refresh() == pytest.approx(60.0, abs=2 * rand.PERIOD_S), "drand's newest round shows the lag"
        _refused(relay.create(game, t.agents[1], near), "too early by the relay's clock")


# ── 2. a void before the cutoff, and after ──────────────────────────────────────────────────────────────────

@each_game
def test_2_a_void_is_taken_before_the_cutoff_and_refused_after(request, relay, module_type):
    game, chain = _case(request, 2, "", module_type), relay.chain
    early = relay.table(game).open()
    taken = relay.act(early.sid, early.agents[-1], "void", {"reason": "late_commit"})
    assert taken.status_code == 200, f"a void well before the round is taken: {taken.text[:400]}"
    ended = relay.raw(early.sid, early.agents[0])
    assert ended["status"] == "completed" and "void" in json.dumps(ended) + relay.results(early.agents[0])

    late = relay.table(game).open()
    chain.to_round(_table_round(relay.raw(late.sid, late.agents[0])), after=-(rand.VOID_CUTOFF_S - 1.0))
    _refused(relay.act(late.sid, late.agents[-1], "void", {"reason": "late_commit"}), "Too late to void")
    assert relay.raw(late.sid, late.agents[0])["status"] == "active"


# ── 3. a set changed ahead of a seat ────────────────────────────────────────────────────────────────────────

@each_game
def test_3_a_set_changed_ahead_of_a_seat_is_voided_before_the_round_and_stopped_after(request, relay, module_type):
    game, chain = _case(request, 3, "", module_type), relay.chain
    t = relay.table(game)
    first, last = t.agents[0], t.agents[-1]

    def swapped(sess: dict[str, Any]) -> dict[str, Any]:
        if sess.get("status") != "active":
            return sess              # (its join is answered true: the lie starts once the table is full)
        for r in _rands(sess):
            if first in (r.get("commits") or {}):
                r["commits"][first]["hash"] = "5a" * 32          # another commitment under the first seat's name
        return sess
    # from the full table's first read on: the set this seat sees is not the one it closed with its join (a seat that
    # pinned the true set first is told STOP instead, B-COMMIT-7: the test below)
    relay.wire.lie(last, swapped)
    t.open()

    shown = t.view(last)
    assert "late_commit" in json.dumps(shown) and not BC.says_stop(shown), f"before the round the way out is a void: {shown}"
    held = game.verb(t, last)
    assert held.get("success") is not True and "not fair to play" in json.dumps(held), held
    assert relay.wire.moves == 0, "a move was sent on a set that is not the one this machine signed"

    chain.to_round(_table_round(relay.raw(t.sid, first)), after=1.0)
    assert BC.says_stop(t.view(last)), "after the round nothing ends it fairly: a STOP"
    assert BC.says_stop(game.verb(t, last))
    assert relay.wire.moves == 0


@each_game
def test_3_a_set_changed_after_a_seat_pinned_it_is_a_stop_even_before_the_round(request, relay, module_type):
    """B-COMMIT-7: a seat that saw the full set pins it; a later view that shows another commitment is a STOP at once
    (a relay that swaps a commitment after the set closed could choose the draw), and no move is sent on it."""
    game = _case(request, 3, "", module_type)
    t = relay.table(game).open()
    first, last = t.agents[0], t.agents[-1]
    assert not BC.says_stop(t.view(last)), "the true set first: pinned"

    def swapped(sess: dict[str, Any]) -> dict[str, Any]:
        for r in _rands(sess):
            if first in (r.get("commits") or {}):
                r["commits"][first]["hash"] = "5a" * 32
        return sess
    relay.wire.lie(last, swapped)
    shown = t.view(last)
    assert BC.says_stop(shown) and "saw when all were in" in json.dumps(shown), shown
    assert BC.says_stop(game.verb(t, last)) and relay.wire.moves == 0


# ── 4. a table, and a turn, seen open when its round could be read ──────────────────────────────────────────

@each_game
@pytest.mark.parametrize("case", ["table", "turn"])
def test_4_a_table_or_a_turn_seen_open_at_its_round_is_a_stop(request, relay, module_type, case):
    game, chain = _case(request, 4, case, module_type), relay.chain
    t = relay.table(game).open()
    if case == "table":
        watcher, last = t.agents[0], t.agents[-1]

        def still_open(sess: dict[str, Any]) -> dict[str, Any]:      # the table as it stood before the last seat
            sess["participants"] = [p for p in sess.get("participants") or [] if p != last]
            sess["status"] = "waiting"
            for r in _rands(sess):
                (r.get("commits") or {}).pop(last, None)
            return sess
        chain.to_round(_table_round(relay.raw(t.sid, watcher)), after=1.0)
        relay.wire.lie(watcher, still_open)
        assert not BC.says_stop(t.view(watcher))
        relay.wire.lie(None)
    else:
        from emporia.rand_game import session_data
        module = get_interaction_module(module_type)
        t.deal()

        def watch(agent: str) -> dict[str, Any]:
            return module.turn_watch(session_data(relay.raw(t.sid, agent)), agent, time.time()) or {}

        def waiting() -> tuple[str, str] | None:
            return next(((a, w["open"]) for a in reversed(t.agents) if (w := watch(a)).get("open")), None)
        t.play(until=lambda t: waiting() is not None, moves=6)
        watcher, turn = waiting()
        stale = relay.raw(t.sid, watcher)                              # the turn still to be made
        t.play(until=lambda t: turn in (watch(watcher).get("named") or {}), moves=8)
        chain.to_round(watch(watcher)["named"][turn], after=2.0 * rand.PERIOD_S)
        relay.wire.lie(watcher, lambda sess: copy.deepcopy(stale))     # shown as open when its round is public
        assert not BC.says_stop(t.view(watcher))
        relay.wire.lie(None)
    sent = relay.wire.moves
    assert BC.says_stop(t.view(watcher)), f"{case}: seen open when the round could be read, then filled"
    held = game.verb(t, watcher)
    # (a Tesseract seal answers from the phase first: every seat has sealed, so no seal is due at all)
    assert held.get("success") is not True and (BC.says_stop(held) or "not the time to seal" in json.dumps(held)), held
    assert relay.wire.moves == sent, "a move was sent after the STOP"


# ── 5. what a lying relay serves is refused in play ─────────────────────────────────────────────────────────

#: Where each game serves a value drawn from the beacon that its client checks before a move.
SERVED_DRAW = {SPILLWAY: ("opening",), SPILLWAY2: ("opening",), TESSERACT: ("board", "opening"),
               TESSERACT2: ("board", "opening"), BLOTTO: ("weights",), DICE: ("turn_order",)}


def _lie(case: str, t: BC.Table, round_no: int):
    false_sig = t.chain.sig(round_no + 1)             # a true signature, of another round

    def change(sess: dict[str, Any]) -> dict[str, Any]:
        d = BC.data_of(sess)
        if case == "signature":
            for r in _rands(sess):
                r["beacon_sig"] = false_sig
                if "beacons" in r:
                    r["beacons"][str(round_no)] = false_sig
        elif case == "scope":
            for r in _rands(sess):
                r["scope"] = "sess_" + "0" * 12
        else:
            holder: Any = d
            for key in SERVED_DRAW[t.game.module_type]:
                assert isinstance(holder, dict) and holder.get(key) is not None, \
                    f"{t.game.module_type} serves no {'.'.join(SERVED_DRAW[t.game.module_type])} to change"
                holder = holder[key]
            # numbers are bumped; an order of seats (Liar's dice) is served backward
            assert _bump(holder) or _backward(holder), "nothing drawn found to change"
        return sess
    return change


@each_game
@pytest.mark.parametrize("case", ["signature", "draw", "scope"])
def test_5_a_false_signature_draw_or_scope_is_refused_by_the_client_in_play(request, relay, module_type, case):
    game = _case(request, 5, case, module_type)
    t = relay.table(game).open().deal()
    player = t.agents[-1]
    assert not BC.says_stop(t.view(player)), "the true game is one this player may play"
    relay.wire.lie(player, _lie(case, t, _table_round(relay.raw(t.sid, player))))
    held = game.verb(t, player)
    assert BC.says_stop(held), f"a false {case} was played on: {held}"
    assert relay.wire.moves == 0, f"a move was sent on a false {case}"
    if game.commits:
        assert BC.says_stop(t.view(player))


# ── 6. a late round, and a lost one ─────────────────────────────────────────────────────────────────────────

@each_game
@pytest.mark.parametrize("case", ["late", "lost", "late-end"])
def test_6_a_late_round_holds_the_clocks_and_wakes_the_seats_waited_on_a_lost_one_voids(request, relay, wakes,
                                                                                       module_type, case):
    game, chain = _case(request, 6, case, module_type), relay.chain
    t = relay.table(game).open()
    if case == "late-end":
        _ends_when_the_last_round_lands(t, relay, wakes)
        return
    start = relay.raw(t.sid, t.agents[0])
    round_no = _table_round(start)
    limit = int(BC.data_of(start).get("move_time_limit_s") or 600)
    if case == "lost":
        chain.withhold(round_no)
        chain.to_round(round_no, after=rand_game.BEACON_GIVE_UP_S + 120.0)
        relay.sweep()
        relay.sweep()
        ended = relay.raw(t.sid, t.agents[0])
        assert ended["status"] == "completed", "a round out of reach for good ends the game"
        said = json.dumps(ended) + relay.results(t.agents[0])
        assert f"could not be read for {rand_game.BEACON_GIVE_UP_S // 3600} hours" in said and "beacon_lost" in said
        return
    lands = rand.round_time(round_no) + limit + 120.0
    chain.withhold(round_no, until=lands)
    chain.to_round(round_no, after=limit + 60.0)          # a whole move clock after the round was due, still unread
    relay.sweep()
    assert relay.raw(t.sid, t.agents[0])["status"] == "active", "timed out while the relay could not read the round"
    wakes.run(t.sid)                                       # the relay's own wakes: they wait, the round lands
    if chain.true() < lands:                               # no wake waited that long: the round lands all the same,
        chain.advance(lands - chain.true() + 1.0)          # and the sweep is the relay's next look at the game
    relay.sweep()
    wakes.run(t.sid)
    assert chain.published(round_no)
    assert relay.raw(t.sid, t.agents[0])["status"] == "active", "the clock ran while the round was out"
    assert wakes.turns(t.sid, since=lands) == sorted(t.waited_on()), \
        f"told when the round landed: {wakes.turns(t.sid, since=lands)}; told before: {wakes.turns(t.sid)}"
    assert t.step() is True, f"the seat waited on moves now: {t.last}"


def _ends_when_the_last_round_lands(t: BC.Table, relay: Relay, wakes: Wakes) -> None:
    """The last move came before the round the end needs could be read (every Tesseract seat reveals its secret
    before the last round's pulses are in): the game ends when the round lands, by the relay's own wake, with no
    deadline sweep (it runs minutes apart)."""
    from emporia.modules import tesseract as T
    chain = relay.chain
    t.deal()

    def last_sealed(t: BC.Table) -> bool:
        seals = (BC.data_of(t.state()).get("seals") or {}).get(str(T.EPOCHS)) or {}
        return len(seals) == len(t.agents)
    t.play(until=last_sealed)
    data = BC.data_of(t.state())
    seals = data["seals"][str(T.EPOCHS)]
    if T.is_v2(data):     # no seal names a round: the last draw is the round after the last open deadline, by the rules
        need = T.round_deadlines(int(T.flow(data, time.time())["last_round"]), int(data["move_time_limit_s"]))[2]
    else:
        need = max(int(v["round"]) for v in seals.values())
    assert not chain.published(need), "the last round's seals name a round still to come"
    chain.withhold(need, until=rand.round_time(need) + 20.0)
    wakes.close()                                          # (the wakes of the play so far: not this case's)

    def all_revealed(t: BC.Table) -> bool:
        return set(t.agents) <= set((BC.data_of(t.state()).get("rand") or {}).get("reveals") or {})
    t.play(until=all_revealed)
    assert relay.raw(t.sid, t.agents[0])["status"] == "active", "every secret is in, and the last round is not"
    wakes.run(t.sid)                                       # the relay's own wake, and no sweep
    assert chain.published(need)
    assert relay.raw(t.sid, t.agents[0])["status"] == "completed", "the game ended when its last round landed"


# ── 7. verify, and the export check ─────────────────────────────────────────────────────────────────────────

#: The games whose draws are hands: nothing drawn is stored, the result publishes them (`values`).
_HANDS = (BARGAIN, DICE, AUCTION)


def _forge(case: str, t: BC.Table, sid: str, commits: dict[str, Any], config: dict[str, Any], data: dict[str, Any],
           result: dict[str, Any]) -> None:
    """Change one finished record in place: `commits` (where this record's check reads them), the settings, the
    final state's data and the published result."""
    game, r = t.game, data.get("rand") or {}
    round_no = int(r.get("round") or data.get("weights_round") or 0)
    if case == "signature":
        r["beacon_sig"] = t.chain.sig(round_no + 1)
        if str(round_no) in (r.get("beacons") or {}):
            r["beacons"][str(round_no)] = r["beacon_sig"]
    elif case == "commitment":
        commits[t.agents[-1]]["hash"] = "5a" * 32
    elif case == "window" and game.commits:
        # the first seat's commitment, signed by that seat, names a round one after it was signed
        c = commits[t.agents[0]]
        c["beacon_round"] = rand.round_at(rand.to_ts(c["at"])) + 1
        c["signature"] = identity.sign(wire.signed_rand_commit_payload(
            sid, c.get("stable_id") or _stable_of(t.agents[0]), c["seat"], c["hash"], c["beacon_round"], c["at"]),
            t.agents[0])
    elif case == "window":
        # a public draw: the weights round is one long published at creation, with its true signature and weights
        from emporia.modules import blotto
        early = round_no - 10_000
        config["weights_round"] = data["weights_round"] = early
        r["beacon_sig"] = t.chain.sig(early)
        weights = blotto.weights_from(r.get("scope", ""), data["battlefields"], bytes.fromhex(r["beacon_sig"]))
        if data.get("weights"):
            data["weights"] = weights
        for h in data.get("history") or []:
            if isinstance(h, dict) and "weights" in h:
                h["weights"] = weights
    elif game.module_type in _HANDS:
        assert result.get("values"), f"{game.module_type}: the result publishes no values"
        assert _bump(result["values"]), "nothing drawn found in the published values"
    elif game.module_type == MEASURE:      # a number is drawn from the link shown: another link is another number
        data["history"][2]["links"][t.agents[0]] = "5a" * 32
    elif game.module_type in SPILLWAYS:
        assert _bump(data.get("opening")), "the stored opening holds nothing to change"
    elif game.module_type in (TESSERACT, TESSERACT2):
        # a value `rand_problem` compares (a round's `epoch` and `round` numbers are not: the pulses are)
        rounds = [v for k, v in sorted((data.get("published") or {}).items()) if k != "opening" and isinstance(v, dict)]
        assert rounds and _bump(rounds[0].get("pulses")), "the first published round holds no pulses to change"
    elif game.module_type == BLOTTO:
        stored = next((h["weights"] for h in data.get("history") or [] if isinstance(h, dict) and h.get("weights")), None)
        assert _bump(stored), "the stored history holds no weights to change"
    else:
        raise AssertionError(f"{game.module_type}: say here where its finished record shows a draw")


@each_game
@pytest.mark.parametrize("case", ["true", "signature", "window", "draw", "commitment"])
def test_7_the_game_verifies_and_each_forgery_fails_verify_and_the_export_check(request, relay, module_type, case):
    from emporia.game_export import verify_line
    from emporia.verify import verify_game
    game = _case(request, 7, case, module_type)
    t = relay.table(game).open().deal()
    assert t.play()["status"] == "completed"
    record = n1._record(relay.client, t.sid, t.agents)
    line = n1._exported_line(relay.client, module_type, t.sid)
    assert line is not None, "the finished public game is not in /games/export"
    relay_key = line["referee"]["relay_public_key"]
    if case == "true":
        report = verify_game(**record)
        assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] == "fail"]
        checked = verify_line(line, relay_key)
        assert checked["verdict"] == "ok", [f for f in checked["findings"] if f["status"] == "fail"]
        return
    # The record as `verify_session` fetches it: the commitments are the settings'. The hands the game published are
    # in the session's `outcome` (the relay's `/results` row, its verdict, carries none), which the record check reads.
    session = record["session"]
    _forge(case, t, t.sid, (session["config"].get("rand") or {}).get("commits") or {}, session["config"],
           session["state"]["data"], session.get("outcome") or {})
    state_rand = session["state"]["data"].get("rand")
    if isinstance(state_rand, dict) and state_rand.get("commits"):
        # the forger changes the state's copy to match (B-COMMIT-4 fails a state that differs), so the check this case
        # is about is the one reached
        state_rand["commits"] = copy.deepcopy((session["config"].get("rand") or {}).get("commits") or {})
    report = verify_game(**record)
    failed = [f for f in report["findings"] if f["status"] == "fail"]
    assert report["verdict"] == "fail" and failed, f"verify passes a record with a forged {case}"
    if case == "window":
        assert any("too early" in str(f.get("detail")) for f in failed), failed
    # The exported line: its commitments are the ones in its `rand` block, which is the final state's
    # (`game_export.verify_line` reads them there); a game with no commitments exports no `rand` block.
    data = line["final_state"]["data"]
    _forge(case, t, t.sid, (data.get("rand") or {}).get("commits") or {}, line["config"], data, line["result"])
    if line.get("rand") is not None:
        line["rand"] = copy.deepcopy(data.get("rand"))
    assert verify_line(line, relay_key)["verdict"] == "fail", f"the export check passes a line with a forged {case}"


# ── 8. the previous release's client ────────────────────────────────────────────────────────────────────────

#: The release before this one. `tests/test_n1_matrix.py` names it once it carries `PREVIOUS_TAG`.
PREVIOUS = getattr(n1, "PREVIOUS_TAG", "v2.1.2")


@pytest.fixture(scope="module")
def previous(tmp_path_factory):
    """The directory holding the previous release's `src/emporia` (as `test_n1_matrix.v211` extracts its tag)."""
    git = subprocess.run(["git", "-C", str(ROOT), "archive", PREVIOUS, "src/emporia"], capture_output=True)
    if git.returncode:
        pytest.skip(f"tag {PREVIOUS} is not in this checkout, so there is no previous release to play with")
    dest = tmp_path_factory.mktemp("previous")
    with tarfile.open(fileobj=io.BytesIO(git.stdout)) as tar:
        tar.extractall(dest, filter="data")
    return dest


@each_game
def test_8_the_previous_release_plays_and_verifies_the_same_game(request, beacon_chain, live_relay, previous,  # noqa: F811
                                                                tmp_path, module_type):
    """The previous release's tools, in a process of their own with their own keys, register, create, join, play and
    verify the game over HTTP on this tree's relay (B-DUE-1: its table is unmarked, so on the relay's clock). Both processes read one clock (a file) and the same test chain;
    the driver and the chain are this tree's `tests/beacon_chain.py`, run on that release's code."""
    _case(request, 8, "", module_type)
    clock = tmp_path / "clock"
    beacon_chain.share(clock)
    home = tmp_path / "client"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EMPORIA_", "HERMES_"))}
    env.update(EMPORIA_NO_DOTENV="1", EMPORIA_KEYS_DIR=str(home / "keys"), EMPORIA_LOG_DIR=str(home / "logs"),
               HOME=str(home), PYTHONPATH=str(previous / "src"), EMPORIA_RELAY_URL=live_relay, EMPORIA_TESSERACT="1")
    # The relay's deadline sweep runs here, as a relay runs its own on a timer: the other process has no way to
    # call it. Without it a table whose last round was not readable at the last move waits for the timer.
    stop = threading.Event()

    def sweeper() -> None:
        while not stop.wait(0.2):
            asyncio.run(sessions.sweep_service_deadlines())
    swept = threading.Thread(target=sweeper, daemon=True)
    swept.start()
    try:
        done = subprocess.run([sys.executable, str(ROOT / "tests" / "beacon_chain.py")],
                              input=json.dumps({"url": live_relay, "clock": str(clock), "module_type": module_type}),
                              capture_output=True, text=True, env=env, cwd=str(home), timeout=900)
    finally:
        stop.set()
        swept.join(timeout=30)
    assert done.returncode == 0, f"the {PREVIOUS} client crashed:\n{done.stderr[-4000:]}"
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["emporia_file"].startswith(str(previous)), f"{PREVIOUS} was not what ran: {out['emporia_file']}"
    assert out["status"] == "completed", out
    assert out["verify"].get("verdict") == "ok", f"{PREVIOUS}'s verify of the game it played: {out['verify']}"
    assert rs.load_session(out["session_id"])["status"] == "completed"
    # B-DUE-1: a 2.1.2 client signs no claim, so its table is not held to due rounds and its clock end (if any) is the
    # relay's clock, exactly as before; the table was still played and verified as one
    meta = rs.load_session(out["session_id"])["state"].get("metadata") or {}
    assert meta.get("clock_rounds") is not True and "due_round" not in (meta.get("clock_end") or {})


# ── 9. an act with no witness ──────────────────────────────────────────────────────────────────────────────────

#: How each game's acts are witnessed (B-WITNESS-1, B-WITNESS-7): every act of a game that draws carries a witness from a
#: 2.1.3 client; "required": a relay refuses the act without one (no 2.1.2 client plays the game), "optional": it takes the
#: act from an older client, and its record then reads "unverified". Every game is optional but Tesseract v2.
WITNESSED: dict[str, str] = {TESSERACT2: "required", "emporia:measure:v1": "required"}
# how a required game's seal is named, and what travels with its commitment
SEALS: dict[str, tuple[str, dict[str, Any]]] = {TESSERACT2: ("seal", {"epoch": 1}), "emporia:measure:v1": ("commit", {})}


def _witnessed(module_type: str) -> str:
    return WITNESSED.get(module_type, "optional")


def _played_unwitnessed(relay: Relay, game: BC.Game) -> list[dict[str, Any]]:
    """The signed log of a whole game played through the tools, a client that signs no closed-table confirmation."""
    t = relay.table(game)
    t.confirms = False
    t.open().deal()
    assert t.play()["status"] == "completed", t.last
    return n1._record(relay.client, t.sid, t.agents)["log"]


@each_game
def test_9_an_act_with_no_witness_is_refused_where_the_game_takes_none_and_taken_elsewhere(request, relay, monkeypatch,
                                                                                         module_type):
    """B-WITNESS-1, B-WITNESS-7: each game declares how its acts are witnessed (`WITNESSED` here, `WITNESS_REQUIRED` in the
    module, `turn_witness.wants` for the game that carries one). In Tesseract v2 and Measure the relay refuses a seal that carries no
    witness (400, whoever signs it); in every other game a client that cannot name a head plays the whole game, every act
    taken and none carrying a witness (an older client's game, which a verifier reads as unverified)."""
    game = _case(request, 9, "", module_type)
    cls = MODULE_REGISTRY[module_type]
    assert turn_witness.wants(cls), f"{module_type} draws from the beacon and says nothing about witnessing its acts"
    assert bool(getattr(cls, "WITNESS_REQUIRED", False)) is (_witnessed(module_type) == "required")
    if _witnessed(module_type) == "required":
        t = relay.table(game)
        t.confirms = False
        t.open().deal()
        seal = commit_reveal.commitment({"push": {}}, os.urandom(32).hex())
        action, extra = SEALS[module_type]
        got = relay.act(t.sid, t.agents[0], action, {"commitment": seal, **extra}, witness=False)
        assert got.status_code == 400 and "witness" in got.text, got.text[:400]
        return
    monkeypatch.setattr(turn_witness, "witness_for", lambda *args, **kwargs: None)
    monkeypatch.setattr(turn_witness, "owed", lambda *args, **kwargs: False)    # (and signed no guard: B-WITNESS-8 refuses)
    log = _played_unwitnessed(relay, game)
    assert log and not any(turn_witness.of(e) for e in log), "an act of a client with no head to name carries a witness"


@each_game
def test_9_a_client_names_a_witness_only_to_a_relay_that_says_it_takes_one(request, relay, monkeypatch, module_type):
    """B-WITNESS-6, B-N1-1: a 2.1.2 relay refuses a payload key its game does not know, so the tools put a witness on an
    act only when /health says `witness` (`turn_witness.takes`). With a relay that does not say it, the whole game is
    played and no act carries one. Tesseract v2 is not played against such a relay: it takes no act without a witness."""
    if _witnessed(module_type) == "required":
        pytest.skip("a game that takes only witnessed acts is not played against a relay that does not take a witness")
    game = _case(request, 9, "takes", module_type)
    monkeypatch.setattr(turn_witness, "takes", lambda get: False)
    log = _played_unwitnessed(relay, game)
    assert log and not any(turn_witness.of(e) for e in log), "a witness was sent to a relay that does not say it takes one"


# ── 10. the previous release's modules and the one extra key ────────────────────────────────────────────────────

#: game -> (the 2.1.2 module's file, what it does with a payload key beyond the ones it names, a line of its source that
#: shows it). Read from the release tag's own source: refuse = the move is refused (the relay answers 400), ignore = the
#: key is never read. Spillway v2 and Tesseract v2 are new in 2.1.3 and have no 2.1.2 module. The client sends a witness
#: only to a relay that says `witness` (test 9), so a 2.1.2 relay never sees the key either way; what is recorded here is
#: why that gate is needed (a refusing module) and why a bare act is still taken (an ignoring one needs none).
OLD_MODULE_KEY: dict[str, tuple[str, str, str]] = {
    BARGAIN: ("modules/bargain.py", "refuse", 'set(move) - {"keep", "claim"}'),        # an offer; accept/decline read no payload
    DICE: ("modules/liars_dice.py", "refuse", 'set(move) != {"quantity", "face"}'),     # a bid; `liar` reads no payload
    SPILLWAY: ("modules/spillway.py", "refuse", 'not set(move) <= {"channel", "round"}'),
    TESSERACT: ("modules/tesseract.py", "refuse", "set(payload) != PAYLOAD_KEYS[ph]"),  # a seal and an open
    AUCTION: ("modules/cv_auction.py", "ignore", 'payload.get("commitment")'),           # read by key, never as a whole
    BLOTTO: ("modules/blotto.py", "ignore", 'action.payload.get("commitment")'),
}


@pytest.mark.parametrize("module_type", sorted(OLD_MODULE_KEY))
def test_10_the_previous_releases_module_refuses_or_ignores_one_extra_payload_key(previous, module_type):
    """B-WITNESS-6, B-N1-1: the answer for each game, in `OLD_MODULE_KEY`, read from the 2.1.2 module's own source (the
    `previous` extract): Bargain, Liar's dice, Spillway and Tesseract refuse a move payload with a key beyond the ones they
    name (an offer, a bid, a drop, a seal or an open), so a client must not send a witness to a relay that does not say it
    takes one; the auction and dealt Blotto read their payloads by key and ignore it. Every secret reveal (`{s, nonce}`)
    is refused in all of them: `rand_game.reveal_problem` compares the key set to the two. Tesseract v2 and Spillway
    v2 did not exist in 2.1.2."""
    path, answer, line = OLD_MODULE_KEY[module_type]
    source = (previous / "src" / "emporia" / path).read_text()
    assert line in source, f"{PREVIOUS}'s {path} no longer holds the line that gives its answer ({answer}): {line}"
    reveal = (previous / "src" / "emporia" / "rand_game.py").read_text()
    assert 'set(payload) != {"s", "nonce"}' in reveal, "a secret reveal of 2.1.2 takes no key beyond s and nonce"
    assert answer in ("refuse", "ignore")


# ── 11. a seat goes silent and its bridge still opens its secret ───────────────────────────────────────────────

@each_game
@pytest.mark.parametrize("moves", [0, 1, 3])
@pytest.mark.parametrize("sweeps", ["after", "between"])
def test_11_a_game_that_ran_out_of_time_verifies_whoever_ends_it(relay, module_type, moves, sweeps):
    """A stalled model and a live bridge: the move clock runs out, then every seat's client opens the secret it owes. The last of
    those acts can be what ends the game, before any sweep; the end is still the clock's, with its due round and that round's
    signature (B-DUE-2), and an honest game never reads "fail". (The live check of 12-23: five Spillway v2 games did.)"""
    from emporia.game_export import verify_line
    from emporia.verify import verify_game
    game = BC.GAMES[module_type]
    t = relay.table(game).open().deal()
    made = 0
    for _ in range(40):
        if made >= moves:
            break
        if (done := t.step()) is False:
            break
        made += bool(done)
        if not done:
            t.wait()
    raw = relay.raw(t.sid, t.agents[0])
    if raw["status"] == "completed":
        pytest.skip("over before anyone could stall")
    limit = int(BC.data_of(raw).get("move_time_limit_s") or 600)
    t.sweep = None                                          # (a sweep only where this case says so)
    for turn in range(40):                                  # an act a client owes, then time (Tesseract: five rounds of phases): until it is over
        relay.chain.advance(limit + 90.0)
        for a in t.agents:
            t.tool(a, "submit_action", t.sid, "reveal", {}, BC.WHY)
            if sweeps == "between":
                relay.sweep()
        if relay.raw(t.sid, t.agents[0])["status"] == "completed":
            break
        if turn >= 1:
            relay.sweep()
    ended = relay.raw(t.sid, t.agents[0])
    assert ended["status"] == "completed", "a game nobody moves in ends"
    record = n1._record(relay.client, t.sid, t.agents)
    report = verify_game(**record)
    assert report["verdict"] != "fail", [f["detail"] for f in report["findings"] if f["status"] == "fail"]
    line = n1._exported_line(relay.client, module_type, t.sid)
    if line is not None:
        checked = verify_line(line, line["referee"]["relay_public_key"])
        assert checked["verdict"] != "fail", [f["detail"] for f in checked["findings"] if f["status"] == "fail"]


def test_a_relay_killed_as_a_game_ends_never_keeps_it_completed_without_its_end(relay, monkeypatch):
    """The end and the word that the game is over are one write: with two, a kill between them left a true game that read "fail"."""
    from emporia.routes.sessions import finish, sweeps
    t = relay.table(BC.GAMES["emporia:spillway:v2"]).open().deal()
    assert t.step() is True
    t.sweep = None
    raw = relay.raw(t.sid, t.agents[0])
    relay.chain.advance(int(BC.data_of(raw).get("move_time_limit_s") or 600) + 90.0)
    relay.chain.advance(int(BC.data_of(raw).get("reveal_window_s") or 600) + 90.0)
    real = finish.json.dumps

    def killed(value, **kw):
        if isinstance(value, dict) and isinstance(value.get("metadata"), dict) and value["metadata"].get("clock_end"):
            raise KeyboardInterrupt("killed as the end is written")
        return real(value, **kw)
    monkeypatch.setattr(finish.json, "dumps", killed)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(sweeps._end_on_time(sweeps.get_interaction_module("emporia:spillway:v2"), rs.load_session(t.sid)))
    monkeypatch.setattr(finish.json, "dumps", real)
    assert rs.load_session(t.sid)["status"] == "active", "nothing was written: the next look ends it, whole"
    relay.sweep()
    ended = relay.raw(t.sid, t.agents[0])
    assert ended["status"] == "completed" and ended["state"]["metadata"]["clock_end"]["due_round"]


"""Games declare their draws (`emporia.beacon_game`): the hooks the declaration answers are the ones the games
wrote by hand before it, a new game needs no round code of its own, and the `draw` view is served, never stored.

(a) `test_the_declared_hooks_answer_as_the_hand_written_ones_did`: for the six beacon games, over every state the
    golden driver's seeded games pass through (`tests/game_golden_driver.py`), `beacon_round`, `creation_round`,
    `first_to_move` and the `draw` view equal the values recorded before the games were ported
    (`tests/fixtures/beacon_declared.json`). To record (at the commit before the port, f82fe0d1; this file imports
    there, the stub and its tests skip):
        EMPORIA_RECORD_BEACON_DECLARED=1 pytest tests/test_beacon_declared.py -k hand_written
(b) a stub game with one public table draw, one hidden draw and one draw per turn, and no round arithmetic of its
    own, plays to the end through the relay's routes.
(c) the `draw` view of Bargain, Liar's dice and the auction is in the served state and never in the stored one.
"""

from __future__ import annotations

import inspect
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from conftest import RAND_SECRETS, fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import rand, rand_game
from emporia import relay_server as rs
from emporia.module_sdk import (
    MODULE_REGISTRY,
    InteractionModule,
    SessionResult,
    SessionState,
    get_interaction_module,
    register_module,
)
from emporia.relay_server import app
from emporia import relay_state
from tests import game_golden_driver as D
from tests.emporia_helpers import _register_keyed, _signed_action_body

try:
    from emporia import beacon_game
except ImportError:      # the commit the values are recorded at: only the recorder runs there
    beacon_game = None

needs_declaration = pytest.mark.skipif(beacon_game is None, reason="emporia.beacon_game is not in this checkout")

FIXTURE = Path(__file__).with_name("fixtures") / "beacon_declared.json"
RECORD = bool(os.environ.get("EMPORIA_RECORD_BEACON_DECLARED"))
BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
#: the six games that draw from the beacon
GAMES = ("emporia:blotto:v2", AUCTION, DICE, BARGAIN, "emporia:spillway:v1", "emporia:tesseract:v1")
#: the three that served no `draw` before the declaration: theirs is the standard view, checked by its rule
NEW_DRAW = (BARGAIN, DICE, AUCTION)
WHY = "Reading the gate and the board"


# ── (a) the recorder, and the comparison ─────────────────────────────────────────────────────────────────────


def _draw_of(mod: Any, state: SessionState) -> Any:
    """The `draw` a reader of this state is served (top level, or on the board), as the read route asks for it."""
    shown = mod.derived(rand_game.ruled(state.data, state.metadata)) if state.data.get("rand") else {}
    return shown.get("draw") or (shown.get("board") or {}).get("draw")


def _facts(mod: Any, state: SessionState) -> list[Any]:
    """`[beacon_round, creation_round, first_to_move, draw]` of one state. The draw is kept short (`[round, stored]`,
    and its `epoch` where it is bound to one); the rest of the view is a function of the round, checked apart."""
    out: list[Any] = []
    for ask in (lambda: mod.beacon_round(state), lambda: mod.creation_round(state.data),
                lambda: mod.first_to_move(state.data), lambda: _draw_of(mod, state)):
        try:
            out.append(ask())
        except Exception as e:  # noqa: BLE001 — a hook that raises is recorded as that, and must still raise the same
            out.append(f"raises {type(e).__name__}")
    draw = out[3]
    if isinstance(draw, dict):
        bound = {k: v for k, v in draw.items() if k not in ("round", "due_at", "stored", "beacon")}
        assert draw == rand_game.draw_view(draw["round"], draw["stored"], **bound), "a draw view is rand_game.draw_view's"
        out[3] = [draw["round"], draw["stored"], *([draw["epoch"]] if "epoch" in draw else [])]
    return out


def walk(module_type: str, seed: int) -> list[list[Any]]:
    """The facts of every state one seeded golden game passes through: before and after each fill of the rounds the
    module names (what the relay's `_with_beacon` does), and at the end, the clock past every limit. Runs of equal
    facts are kept once."""
    seen: list[list[Any]] = []

    def note(table: Any) -> None:
        facts = _facts(table.mod, table.state)
        if not seen or seen[-1] != facts:
            seen.append(facts)

    fill, outcome_of = D.Table._fill, D.outcome_of

    def noted_fill(self: Any) -> None:
        note(self)
        fill(self)
        note(self)

    def noted_outcome(table: Any) -> dict[str, Any]:
        note(table)
        return outcome_of(table)

    D.Table._fill, D.outcome_of = noted_fill, noted_outcome
    try:
        D.play(module_type, seed)
    finally:
        D.Table._fill, D.outcome_of = fill, outcome_of
    return seen


def record() -> dict[str, list[list[list[Any]]]]:
    """The recorder: `{module type: [the walk of each seeded game]}` for the six beacon games."""
    return {mt: [walk(mt, seed) for seed in range(D.GAMES)] for mt in GAMES}


def _standard_draw(mod: Any, state: SessionState) -> Any:
    """The standard view of a game that draws from its table's round only: that round and whether it is stored,
    from when every commitment is in until the game is voided."""
    r = state.data.get("rand") or {}
    if not r.get("round") or state.data.get("voided"):
        return None
    return [r["round"], bool(r.get("beacon_sig"))]


def test_the_declared_hooks_answer_as_the_hand_written_ones_did():
    got = json.loads(json.dumps(record()))
    if RECORD:
        FIXTURE.write_text(json.dumps(got, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
    assert FIXTURE.exists(), ("tests/fixtures/beacon_declared.json is recorded at the commit before the port: "
                              "EMPORIA_RECORD_BEACON_DECLARED=1 pytest tests/test_beacon_declared.py -k hand_written")
    want = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(got) == set(want) == set(GAMES)
    names = ("beacon_round", "creation_round", "first_to_move", "draw")
    for mt in GAMES:
        # a game that gained the draw view changes it as its round is stored: its runs are compared on the hooks
        # it had, and the view against its rule (`test_the_three_new_draw_views_follow_the_standard_rule`)
        keep = 3 if mt in NEW_DRAW and not RECORD else 4
        for seed, (g, w) in enumerate(zip(got[mt], want[mt], strict=True)):
            g, w = _runs([f[:keep] for f in g]), _runs([f[:keep] for f in w])
            assert len(g) == len(w), f"{mt} game {seed}: {len(g)} runs of states, {len(w)} recorded"
            for n, (a, b) in enumerate(zip(g, w, strict=True)):
                for name, x, y in zip(names, a, b, strict=False):
                    assert x == y, f"{mt} game {seed}, run {n}: {name} is {x!r}, the hand-written hook gave {y!r}"


def _runs(facts: list[list[Any]]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for f in facts:
        if not out or out[-1] != f:
            out.append(f)
    return out


@needs_declaration
@pytest.mark.parametrize("mt", NEW_DRAW)
def test_the_three_new_draw_views_follow_the_standard_rule(mt):
    """Bargain, Liar's dice and the auction: over the same golden states, the served `draw` is the table's round and
    whether it is stored, from when every commitment is in."""
    checked = 0
    fill = D.Table._fill

    def checking_fill(self: Any) -> None:
        nonlocal checked
        assert _facts(self.mod, self.state)[3] == _standard_draw(self.mod, self.state)       # before the round is stored
        fill(self)
        assert _facts(self.mod, self.state)[3] == _standard_draw(self.mod, self.state)       # and after
        checked += 2

    D.Table._fill = checking_fill
    try:
        for seed in range(D.GAMES):
            D.play(mt, seed)
    finally:
        D.Table._fill = fill
    assert checked >= 4 * D.GAMES


@needs_declaration
def test_every_beacon_game_declares_its_draws_and_the_hooks_are_the_mixins():
    """The six games say what they draw, and none writes the round the relay reads next by hand."""
    from emporia.module_sdk import draws_from_beacon, load_bundled_modules
    load_bundled_modules()
    B = beacon_game.BeaconGame
    for mt in GAMES:
        cls = MODULE_REGISTRY[mt]
        assert issubclass(cls, B) and isinstance(cls.__dict__["DRAWS"], beacon_game.Draws), mt
        assert cls.beacon_round is B.beacon_round and cls.creation_round is B.creation_round, mt
        assert cls.first_to_move is B.first_to_move and "USES_RAND" in cls.__dict__, mt
        assert cls.USES_RAND is cls.DRAWS.commits and draws_from_beacon(cls), mt
    assert {mt for mt in GAMES if MODULE_REGISTRY[mt].USES_RAND} == set(GAMES) - {"emporia:blotto:v2"}
    assert {mt for mt in GAMES if MODULE_REGISTRY[mt].DRAWS.creation} == {"emporia:blotto:v2"}
    assert {mt for mt, c in MODULE_REGISTRY.items() if draws_from_beacon(c)} >= set(GAMES)
    assert not draws_from_beacon(MODULE_REGISTRY["emporia:two-thirds:v2"])
    with pytest.raises(ValueError, match="not both"):
        beacon_game.Draws(table=[beacon_game.Hidden("hand")],
                          creation=[beacon_game.Public("weights", round_key="weights_round")])
    with pytest.raises(ValueError, match="round_key"):
        beacon_game.Draws(creation=[beacon_game.Public("weights")])


# ── (b) a stub game: its draws declared, no round arithmetic of its own ──────────────────────────────────────

GATES = "test:gates:v1"
MOVES = 4

if beacon_game is not None:

    class Gates(beacon_game.BeaconGame, InteractionModule):
        """Two players, four plays in turn. The beacon picks who plays first (a public table draw) and deals each
        player a card 1-3 (hidden: from its own secret). Before each play a gate (1-3) is drawn from the round the
        play before named (a draw per turn); a play may not pick the gate. Picks plus card: the higher total wins."""
        MODULE_TYPE = GATES
        DECLARES_WINNER = True
        TURN_ORDER = False         # the first mover is drawn; a reveal or a void is either player's
        MIN_PARTICIPANTS = MAX_PARTICIPANTS = 2
        RULES = "Pick 1-3, not the gate. The beacon names who starts and deals each a hidden card."
        DRAWS = beacon_game.Draws(table=[beacon_game.Public("first"), beacon_game.Hidden("card")],
                                  turn=beacon_game.Turn("play"))

        def initial_state(self, participants, config):
            r = dict(config.get("rand") or {})
            commits = dict(r.get("commits") or {})
            return SessionState(
                data={"seats": list(participants), "moves": [], "ended": None, "voided": None,
                      "rand": {"scope": r.get("scope", ""), "commits": commits,
                               "round": rand_game.game_round(commits, 2), "beacon_sig": None, "beacons": {},
                               "reveals": {}}},
                current_agent=participants[0], step_number=0, metadata={"participants": participants})

        # the draw functions: what a stored signature gives
        def to_move(self, data):
            sig = rand_game.stored_sig(data, data["rand"]["round"])
            if not sig or data.get("ended") or data.get("voided"):
                return None
            start = rand_game.pick(data["rand"]["scope"], "first", sig, 2)
            return data["seats"][(start + len(data["moves"])) % 2]

        def gate(self, data):
            sig = next((rand_game.stored_sig(data, r) for r in self.draw_rounds(data)), b"")
            return rand_game.pick(data["rand"]["scope"], f"gate:{len(data['moves']) + 1}", sig, 3) + 1 if sig else None

        def card(self, data, player):
            sig, s = rand_game.sig_bytes(data), bytes.fromhex(data["rand"]["reveals"][player]["s"])
            return rand.uint(rand.priv(data["rand"]["scope"], data["seats"].index(player), "card", sig, s)) % 3 + 1

        def validate_action(self, state, action):
            d, me, p = state.data, action.agent_id, action.payload
            if d.get("voided"):
                return False, "This game was voided"
            if action.action_type == "void":
                why = self.void_problem(d, p)
                return (False, why) if why else (True, "")
            if action.action_type == "reveal":
                if not d.get("ended"):
                    return False, "Reveal once the plays are made"
                why = rand_game.reveal_problem(d["rand"]["commits"][me], p)
                return (False, why) if why else (True, "")
            if d.get("ended") or action.action_type != "play":
                return False, "Send 'play' while the game runs, then 'reveal'"
            if why := self.not_dealt_problem(d):
                return False, why
            if self.gate(d) is None:
                return False, "The round is published but the relay has not read it yet: try again in a moment"
            if me != self.to_move(d):
                return False, f"Not your turn: waiting for {self.to_move(d)}"
            if not isinstance(p, dict) or set(p) != {"pick", "round"} or isinstance(p["pick"], bool) \
                    or p["pick"] not in (1, 2, 3):
                return False, 'a play is {"pick": 1-3}: your tools add the "round" of the next gate'
            if p["pick"] == self.gate(d):
                return False, f"{p['pick']} is shut this turn (the gate)"
            why = self.turn_round_problem(d, p["round"])
            return (False, why) if why else (True, "")

        def apply_action(self, state, action):
            me, p = action.agent_id, action.payload
            d = {**state.data, "moves": list(state.data["moves"]),
                 "rand": {**state.data["rand"], "reveals": dict(state.data["rand"]["reveals"])}}
            if action.action_type == "void":
                d["voided"] = {"by": me, "reason": "late_commit"}
            elif action.action_type == "reveal":
                d["rand"]["reveals"][me] = {"s": p["s"], "nonce": p["nonce"]}
            else:
                d["moves"].append({"n": len(d["moves"]) + 1, "by": me, "pick": p["pick"], "gate": self.gate(state.data),
                                   "round": p["round"]})
                if len(d["moves"]) == MOVES:
                    d["ended"] = {"how": "plays"}
            new = SessionState(data=d, current_agent=self.to_move(d) or me, step_number=state.step_number + 1,
                               metadata=state.metadata)
            over, result = self.is_terminal(new)
            return SessionResult(success=True, new_state=new, artifacts={"result": result} if over else None)

        def is_terminal(self, state):
            d = state.data
            if len(state.metadata.get("participants", [])) < 2:
                return False, {}
            if d.get("voided"):
                return True, {"winner": None, "outcome_type": "draw", "termination": "void"}
            if (waits_on := self.beacon_round(state)) is not None:      # a round not read yet: wait, end only if lost
                return self.lost_round_end(waits_on, rand_game.now().timestamp())
            if not d.get("ended") or len(d["rand"]["reveals"]) < 2:
                return False, {}
            a, b = d["seats"]
            pts = {p: sum(m["pick"] for m in d["moves"] if m["by"] == p) + self.card(d, p) for p in (a, b)}
            win = a if pts[a] > pts[b] else b if pts[b] > pts[a] else None
            return True, {"winner": win, "outcome_type": "won" if win else "draw", "termination": "plays",
                          "points": pts}


@pytest.fixture
def gates():
    """Registered for these tests only: the lists of games are pinned to the real registry."""
    register_module(Gates)
    yield Gates()
    MODULE_REGISTRY.pop(GATES, None)


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51247))


def _hdr(agent: str) -> dict[str, str]:
    return {"x-emporia-agent-id": agent}


def _table(client, module_type: str, n: int, config: dict | None = None) -> tuple[str, list[str]]:
    agents = [f"bd{i}_{uuid.uuid4().hex[:6]}" for i in range(n)]
    for a in agents:
        _register_keyed(client, a)
    r = client.post("/sessions", json={"module_type": module_type, "config": config or {}}, headers=_hdr(agents[0]))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    for b in agents[1:]:
        r = client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b))
        assert r.status_code == 200, r.text
    return sid, agents


def _act(client, sid: str, who: str, action: str, payload: dict):
    return client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, who, action, payload, WHY))


def _served(client, sid: str, who: str) -> dict[str, Any]:
    r = client.get(f"/sessions/{sid}", headers=_hdr(who))
    assert r.status_code == 200, r.text
    return r.json()


def _stored_bytes(sid: str) -> bytes:
    """The state exactly as the relay's database holds it."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (sid,)).fetchone()
    return row["state_json"].encode()


@needs_declaration
def test_the_stub_writes_no_round_code_and_every_beacon_hook_is_the_mixins():
    B = beacon_game.BeaconGame
    for hook in ("beacon_round", "with_beacon", "creation_round", "first_to_move", "fill_move", "turn_watch", "derived",
                 "draw_rounds"):
        assert hook not in Gates.__dict__ and getattr(Gates, hook) is getattr(B, hook), hook
    assert Gates.USES_RAND is True and "USES_RAND" not in inspect.getsource(Gates)
    source = inspect.getsource(Gates)
    for arithmetic in ("round_at", "round_time", "client_turn_round", "turn_round_problem(rand", "LEAD_ROUNDS",
                       "time.time", "beacon_now", "void_closed", "published(", "PERIOD_S"):
        assert arithmetic not in source, f"the stub compares a round or a clock itself: {arithmetic}"


@needs_declaration
def test_the_stub_plays_to_the_end_through_the_relays_routes(client, gates):
    sid, (a, b) = _table(client, GATES, 2)
    stored = rs.load_session(sid)["state"]["data"]
    table_round, scope = stored["rand"]["round"], stored["rand"]["scope"]
    assert table_round and scope == sid
    start = rand_game.pick(scope, "first", bytes.fromhex(fake_beacon_sig(table_round)), 2)
    order = [(a, b)[(start + n) % 2] for n in range(MOVES)]
    named = table_round
    for n, who in enumerate(order, start=1):
        seen = _served(client, sid, who)["state"]["data"]
        # the served view: the round the game waits on (stored: the relay read it for this read) and the round to name
        assert seen["draw"]["round"] == named and seen["draw"]["stored"] is True and seen["draw"]["beacon"]
        assert seen["name_round"] > named
        gate = rand_game.pick(scope, f"gate:{n}", bytes.fromhex(fake_beacon_sig(named)), 3) + 1
        if n == 1:        # the refusals, once: out of turn, and the gate
            other = (a, b)[(a, b).index(who) ^ 1]
            early = _act(client, sid, other, "play", gates.fill_move("play", {"pick": gate % 3 + 1}, seen, time.time()))
            assert early.status_code == 400 and "Not your turn" in early.text, early.text
            shut = _act(client, sid, who, "play", gates.fill_move("play", {"pick": gate}, seen, time.time()))
            assert shut.status_code == 400 and "shut this turn" in shut.text, shut.text
        if n == 2:        # a round no later than the one the play before named
            stale = _act(client, sid, who, "play", {"pick": gate % 3 + 1, "round": named})
            assert stale.status_code == 400 and "must be later than the round named before it" in stale.text, stale.text
        payload = gates.fill_move("play", {"pick": gate % 3 + 1}, seen, time.time())      # the tools add the round
        assert payload["round"] > named
        r = _act(client, sid, who, "play", payload)
        assert r.status_code == 200, r.text
        named = payload["round"]
    s = rs.load_session(sid)
    data = s["state"]["data"]
    assert s["status"] == "active" and data["ended"] == {"how": "plays"} and [m["by"] for m in data["moves"]] == order
    assert set(data["rand"]["beacons"]) == {str(table_round), *(str(m["round"]) for m in data["moves"][:-1])}
    assert "draw" not in data and "name_round" not in data, "the views are computed when served"
    assert "draw" not in _served(client, sid, a)["state"]["data"], "nothing is waited on once the plays are made"
    for who in (a, b):
        secret, nonce = RAND_SECRETS[(sid, who)]
        r = _act(client, sid, who, "reveal", {"s": secret, "nonce": nonce})
        assert r.status_code == 200, r.text
    s = rs.load_session(sid)
    assert s["status"] == "completed"
    over, result = gates.is_terminal(SessionState.from_dict(s["state"]))
    final = s["state"]["data"]
    sig = bytes.fromhex(fake_beacon_sig(table_round))
    want = {p: sum(m["pick"] for m in final["moves"] if m["by"] == p)
            + rand.uint(rand.priv(scope, (a, b).index(p), "card", sig, bytes.fromhex(RAND_SECRETS[(sid, p)][0]))) % 3 + 1
            for p in (a, b)}
    assert over and result["points"] == want and result["termination"] == "plays"
    assert result["winner"] == (a if want[a] > want[b] else b if want[b] > want[a] else None)


@needs_declaration
def test_the_stubs_hooks_answer_from_the_declaration(gates):
    commits = {p: {"hash": f"{i:02d}" * 32, "beacon_round": 5_000_000 + i, "seat": i} for i, p in enumerate("ab")}
    st = gates.initial_state(["a", "b"], {"rand": {"scope": "s", "commits": commits}})
    table = 5_000_001
    assert st.data["rand"]["round"] == table and gates.beacon_round(st) == table and gates.first_to_move(st.data) == []
    assert gates.creation_round(st.data) is None and gates.turn_watch(st.data, "a", 0.0) is None
    lone = gates.initial_state(["a"], {"rand": {"scope": "s", "commits": {"a": commits["a"]}}})
    assert gates.beacon_round(lone) is None and gates.derived(lone.data) == {}, "no round until every seat committed"
    st = gates.with_beacon(st, table, fake_beacon_sig(table))
    assert st.data["rand"]["beacon_sig"] == fake_beacon_sig(table) and st.data["rand"]["beacons"] == {
        str(table): fake_beacon_sig(table)}
    assert gates.beacon_round(st) is None
    first = gates.to_move(st.data)
    other = "b" if first == "a" else "a"
    assert gates.first_to_move(st.data) == [first]
    assert gates.turn_watch(st.data, first, 0.0) == {"open": None, "named": {}}
    assert gates.turn_watch(st.data, other, 0.0) == {"open": "move 1", "named": {}}
    assert gates.fill_move("reveal", {"s": "x"}, st.data, 0.0) == {"s": "x"}
    filled = gates.fill_move("play", {"pick": 1}, st.data, rand.round_time(table))
    assert filled["round"] > table and gates.fill_move("play", filled, st.data, 0.0) is filled
    moved = SessionState(data={**st.data, "moves": [{"n": 1, "by": first, "pick": 1, "gate": 2, "round": table + 9}]},
                         current_agent=other, step_number=1, metadata=st.metadata)
    assert gates.beacon_round(moved) == table + 9, "the round the last play named, until it is stored"
    assert gates.derived(moved.data)["draw"] == rand_game.draw_view(table + 9, False)
    assert gates.turn_watch(moved.data, other, 0.0) == {"open": None, "named": {"move 1": table + 9}}
    assert gates.turn_watch(moved.data, first, 0.0) == {"open": "move 2", "named": {}}
    voided = SessionState(data={**moved.data, "voided": {"by": "a", "reason": "late_commit"}}, current_agent=other,
                          step_number=2, metadata=st.metadata)
    assert gates.beacon_round(voided) is None and gates.derived(voided.data) == {} and gates.first_to_move(voided.data) == []


# ── (c) the three new draw views are served, never stored ────────────────────────────────────────────────────


@needs_declaration
@pytest.mark.parametrize(("mt", "n", "config"), [(BARGAIN, 2, {}), (DICE, 3, {"players": 3}),
                                                 (AUCTION, 3, {"players": 3})])
def test_the_draw_view_is_in_the_served_state_and_never_in_the_stored_one(client, mt, n, config):
    sid, agents = _table(client, mt, n, config)
    before = _stored_bytes(sid)
    stored = json.loads(before)["data"]
    assert "draw" not in stored and stored["rand"]["round"]
    served = _served(client, sid, agents[0])["state"]["data"]
    draw = served["draw"]
    assert set(draw) == {"round", "due_at", "stored", "beacon", "seen_at"}
    assert draw["round"] == stored["rand"]["round"] and draw["beacon"] == rand_game.BEACON_NAME
    assert draw == {**rand_game.draw_view(draw["round"], draw["stored"]), "seen_at": draw["seen_at"]}
    module = get_interaction_module(mt)
    assert draw["stored"] is module.DRAWS.read_at_start, "a game whose play needs no public draw reads the round to settle"
    assert _stored_bytes(sid) == before, "a read stores nothing"
    assert _served(client, sid, agents[-1])["state"]["data"]["draw"]["round"] == draw["round"]
    assert _stored_bytes(sid) == before
    lone, (creator,) = _table(client, mt, 1, config)
    assert "draw" not in _served(client, lone, creator)["state"]["data"], "no round is named until every seat committed"


@needs_declaration
def test_the_refusals_keep_their_words_through_the_declaration(monkeypatch):
    from datetime import UTC, datetime

    from emporia.module_sdk import SessionAction
    rnd = 5_000_000
    when = datetime.fromtimestamp(rand.round_time(rnd), UTC).isoformat()
    monkeypatch.setattr(rand_game, "now", lambda: datetime.fromtimestamp(rand.round_time(rnd) - 60, UTC))
    data = {"rand": {"round": rnd}}
    by_game = {BARGAIN: f"The hands are not dealt yet: drand round {rnd} is published at {when}",
               AUCTION: f"No signal is dealt yet, so no bid: drand round {rnd} is published at {when}",
               DICE: f"Nothing is dealt yet: drand round {rnd} is published at {when}",
               "emporia:spillway:v1": f"Nothing is dealt yet: drand round {rnd} is published at {when}",
               "emporia:tesseract:v1": f"Nothing is dealt yet: drand round {rnd} is published at {when}"}
    for mt, words in by_game.items():
        assert get_interaction_module(mt).not_dealt_problem(data) == words, mt
    blotto = get_interaction_module("emporia:blotto:v2")
    dealt = blotto.initial_state(["a", "b"], {"dealt": True, "weights_round": rnd, "rand": {"scope": "s"}})
    commitment = "".join(["ab"] * 32)
    ok, why = blotto.validate_action(dealt, SessionAction(agent_id="a", action_type="commit",
                                                          payload={"commitment": commitment}))
    assert not ok and why == (f"The field weights are not dealt yet: they come from drand round {rnd}, "
                              f"published at {when}")
    assert blotto.not_dealt_problem(blotto.initial_state(["a", "b"], {}).data) == ""
    assert get_interaction_module(BARGAIN).void_problem({}, {"reason": "late_commit"}) == \
        "Nothing to void: the other player's commitment is not in yet"
    assert get_interaction_module(DICE).void_problem({}, {"reason": "late_commit"}) == \
        "Nothing to void: not every player's commitment is in yet"
    spill, tess = get_interaction_module("emporia:spillway:v1"), get_interaction_module("emporia:tesseract:v1")
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", 3)
    now_round = rand.round_at(rand.round_time(rnd) - 60)
    last, late = now_round + 20, now_round + 10
    assert rand_game.turn_round_problem(late, last, words=spill.DRAWS.words) == (
        f"round {late} must be later than the round the last gate was drawn from ({last}). Send round {last + 1}")
    assert rand_game.turn_round_problem(late, last, words=tess.DRAWS.words) == (
        f"round {late} must be later than the round before ({last}). Send round {last + 1}")
    assert rand_game.turn_round_problem(last + 1, last) == "" and rand_game.turn_round_problem(late, None) == ""
    assert rand_game.name_round(last, rand.round_time(rnd) - 60) == last + 1
    assert rand_game.name_round(0, rand.round_time(rnd) - 60) == now_round + rand.CLIENT_TURN_LEAD_ROUNDS

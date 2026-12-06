"""F-C "before": every game module replayed with a fixed clock, and the `your_turn` frames of the six call sites.

Recorded at rel-2.1.1. The refactor (a shared game kit, `session_notify`) must leave every hash and every frame
as it is.

1. Golden replays. `tests/game_golden_driver.py` plays 20 seeded games of every registered module type through
   `initial_state` / `validate_action` / `apply_action`, the clock fixed (one in four stops early, the clock jumps
   a day past every limit, and what the next move is refused with is recorded). Per game: the hash of
   `state.data` after the opening and after each action, and the outcome `is_terminal` gives at the end.
   `tests/fixtures/game_golden/<module>.json`.
2. The six `your_turn` call sites in `routes/sessions.py` (`_remind`, `_tell_when_drawn`, `_tell_when_open`,
   `_start`, and the two in `submit_action`), captured at the relay's own door (`rs.broadcast_to_agent`) while real
   sessions are played through the test client. `tests/fixtures/game_golden/your_turn_sites.json`.

To record afresh (only when an owner has decided a rule or a frame changes, in a feature commit):
    EMPORIA_RECORD_GOLDEN=1 pytest tests/test_game_golden.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from conftest import RAND_SECRETS  # noqa: F401  (the games' helpers read it)
from fastapi.testclient import TestClient

from emporia import calls, commit_reveal, frame_types
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes import session_notify, sessions
from tests import game_golden_driver as D
from tests import test_bargain as BG
from tests import test_games_pack as GP
from tests.emporia_helpers import _register_keyed, _signed_action_body
from tests.sample_game import DUEL

FIXTURES = Path(__file__).with_name("fixtures") / "game_golden"
RECORD = bool(os.environ.get("EMPORIA_RECORD_GOLDEN"))


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _store(name: str, data: dict) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    (FIXTURES / f"{name}.json").write_text(json.dumps(data, indent=0, sort_keys=True) + "\n", encoding="utf-8")


# ── 1. the golden replays ────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", sorted(D.FILES))
def test_golden_replay(name):
    got = {D.fixture_key(mt): D.play_all(mt) for mt in D.FILES[name]}
    if RECORD:
        _store(name, got)
    want = _load(name)
    assert set(got) == set(want)
    for mt in want:
        assert len(got[mt]) == len(want[mt]) == D.GAMES
        for g, w in zip(got[mt], want[mt], strict=True):
            assert g == w, f"{mt} game {w['seed']}: its states or its outcome are not what they were"


def test_every_registered_module_type_is_replayed():
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    covered = {mt for types in D.FILES.values() for mt in types} | {DUEL}      # the suite's own game is no golden game
    assert set(MODULE_REGISTRY) <= covered, f"no golden replay for {sorted(set(MODULE_REGISTRY) - covered)}"


def test_the_replays_reach_every_kind_of_ending():
    """The fixtures are worth something only if the games end in more than one way: a result, a draw, a clock."""
    terms = {mt: {g["outcome"]["termination"] for g in games} for name in D.FILES for mt, games in _load(name).items()}
    assert len(terms["emporia:blotto:v2"]) >= 2 and len(terms["emporia:spillway:v1"]) >= 3
    assert "timeout" in terms["emporia:liars-dice:v1"] and "forfeit" in terms["emporia:cv-auction:v1"]
    late = [g["late"] for name in D.FILES for games in _load(name).values() for g in games if g["late"]]
    assert len(late) >= 3
    timed = [g for name in D.FILES for games in _load(name).values() for g in games
             if g["outcome"]["termination"] in ("timeout", "forfeit", "unrevealed", "void")]
    assert len(timed) >= 30      # the clock ran out on a move, a reveal or a deal


# ── 2. the six your_turn call sites ──────────────────────────────────────────────────────────────────────────

_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:\+00:00|Z)?")


class Door:
    """Records every `your_turn` the relay sends (the call sites' own door), and sets the timers aside so each
    site is run by the test when it means to."""

    def __init__(self, monkeypatch):
        self.frames: list[tuple[str, dict]] = []
        self._send = rs.broadcast_to_agent
        monkeypatch.setattr(rs, "broadcast_to_agent", self._on_frame)
        monkeypatch.setattr(sessions, "_schedule", self._park)

    async def _on_frame(self, agent, msg, *a, **k):
        if isinstance(msg, dict) and msg.get("type") == "your_turn":
            self.frames.append((agent, json.loads(json.dumps(msg, default=str))))
        return await self._send(agent, msg, *a, **k)

    @staticmethod
    def _park(coro):
        coro.close()

        class _Task:
            def add_done_callback(self, *_a): ...
            def cancel(self): ...
            def done(self): return True
        return _Task()

    def take(self, names: dict[str, str]) -> list[dict]:
        """The frames since the last take, who got each and what it says, with ids and times made stable."""
        out = []
        for agent, frame in self.frames:
            text = json.dumps({"to": agent, **frame}, sort_keys=True)
            for real, label in names.items():
                text = text.replace(real, label)
            out.append(json.loads(_TIME.sub("<time>", text)))
        self.frames.clear()
        # recipients are told in the order the relay walks its seats: recorded by step, then by name
        return sorted(out, key=lambda f: (f.get("step_number", -1), f["to"]))


@pytest.fixture
def door(monkeypatch):
    return Door(monkeypatch)


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51895))


def _duel(client):
    white, black = f"cw_{uuid.uuid4().hex[:8]}", f"cb_{uuid.uuid4().hex[:8]}"
    for p in (white, black):
        _register_keyed(client, p)
    sid = client.post("/sessions", json={"module_type": "emporia:duel:v1", "creator_agent_id": white},
                      headers={"x-emporia-agent-id": white}).json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": black},
                       headers={"x-emporia-agent-id": black}).status_code == 200
    return sid, white, black


def _duel_move(client, sid, who, move):
    r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(
        client, sid, who, "move", {"move": move}, "Playing the next move in the line"))
    assert r.status_code == 200, r.text


def _picks_game(client, module, picks):
    players = [f"pk{i}_{uuid.uuid4().hex[:6]}" for i in range(len(picks))]
    for p in players:
        _register_keyed(client, p)
    hdr = {"x-emporia-agent-id": players[0]}
    sid = client.post("/sessions", json={"module_type": module, "creator_agent_id": players[0],
                                         "config": {"players": len(players)}}, headers=hdr).json()["session_id"]
    for p in players[1:]:
        assert client.post(f"/sessions/{sid}/join", json={"agent_id": p}, headers={"x-emporia-agent-id": p}).status_code == 200
    return sid, players


def _act(client, sid, who, action, payload):
    r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, who, action, payload, "Picking what they will avoid"))
    assert r.status_code == 200, r.text


def _labels(sid, agents):
    return {sid: "<sid>", **{a: f"<{chr(97 + i)}>" for i, a in enumerate(agents)}}


def scenario_turn_order_hand_over(client, door):
    """submit_action, a turn-order game: the next player hears `your_turn` with the move that was made."""
    sid, white, black = _duel(client)
    names = _labels(sid, [white, black])
    door.take(names)
    _duel_move(client, sid, white, "a1")
    first = door.take(names)
    _duel_move(client, sid, black, "b1")
    return {"after_white": first, "after_black": door.take(names)}


def scenario_simultaneous_start_and_phase_change(client, door):
    """`_start` of a simultaneous game, then submit_action's waiting list when the phase changes and when it ends."""
    sid, players = _picks_game(client, "emporia:lowest-unique:v2", (1, 1, 3, 2))
    names = _labels(sid, players)
    started = door.take(names)
    nonces = {p: commit_reveal.new_nonce() for p in players}
    for p, pick in zip(players, (1, 1, 3, 2), strict=True):
        _act(client, sid, p, "commit", {"commitment": calls.commitment(pick, None, nonces[p])})
    committed = door.take(names)
    for p, pick in zip(players, (1, 1, 3, 2), strict=True):
        _act(client, sid, p, "reveal", {"move": pick, "nonce": nonces[p]})
    return {"start": started, "after_commits": committed, "after_reveals": door.take(names)}


def _dice_table(client, door, second_is_creator: bool):
    """A three-player Liar's dice table whose beacon order has (or has not) the creator second. The order is drawn
    from the session's own id, so tables are made until one fits."""
    for _ in range(40):
        sid, agents = GP._game(client, GP.DICE, 3)
        started = door.take(_labels(sid, agents))
        order = GP._order(sid)
        if (order[1] == agents[0]) == second_is_creator:
            names = {sid: "<sid>", **{a: f"<{n}>" for a, n in zip(order, ("first", "second", "third"), strict=True)}}
            return sid, order, names, started
    raise AssertionError("no table with the wanted order in 40 tries")


def scenario_dice_reveal_after_the_call(client, door):
    """submit_action when a move ends the play and every player owes a reveal: all are told, with `reveal_by`."""
    sid, order, names, started = _dice_table(client, door, second_is_creator=False)
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    first = door.take(names)
    assert GP._act(client, sid, order[1], "bid", {"quantity": 1, "face": 3}).status_code == 200
    assert GP._act(client, sid, order[2], "liar").status_code == 200
    return {"start": started, "after_first_bid": first, "after_liar": door.take(names)}


def scenario_dice_first_bid_hands_over_to_the_creator(client, door):
    """Recorded as it is: the first hand-over goes by comparing the next player with the stored `current_agent`, which
    before any move is the creator. When the beacon makes the creator second, the first bid tells nobody."""
    sid, order, names, started = _dice_table(client, door, second_is_creator=True)
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    first = door.take(names)
    assert GP._act(client, sid, order[1], "bid", {"quantity": 1, "face": 3}).status_code == 200
    return {"after_first_bid": first, "after_second_bid": door.take(names)}


def test_the_first_bid_tells_the_creator_when_the_creator_bids_second(client, door):
    got = scenario_dice_first_bid_hands_over_to_the_creator(client, door)
    assert [f["to"] for f in got["after_first_bid"]] == ["<second>"]


def test_the_first_bargain_offer_tells_the_joiner(client, door):
    """Bargain always opens with the creator, so the stored `current_agent` (the creator) never hides the first
    hand-over the way it did in Liar's dice; pinned so a change to the opening rule keeps waking the joiner."""
    sid, a, b = BG._game(client)
    names = _labels(sid, [a, b])
    door.take(names)
    assert BG._act(client, sid, a, "offer", {"keep": {"silk": 1}}).status_code == 200
    assert [(f["type"], f["to"]) for f in door.take(names)] == [(session_notify.YOUR_TURN, names[b])]


def test_the_your_turn_type_is_the_registrys():
    assert session_notify.YOUR_TURN in frame_types.FRAME_TYPES


def scenario_reminders(client, door):
    """`_remind`: a turn-order game, a simultaneous phase, and a reveal."""
    sid, white, black = _duel(client)
    names = _labels(sid, [white, black])
    door.take(names)
    with patch.object(sessions.asyncio, "sleep", new=AsyncMock()):
        asyncio.run(sessions._remind(sid, [white], 0, 150.0, False))
        turn = door.take(names)
        asyncio.run(sessions._remind(sid, [black], 0, 150.0, False))
        wrong_player = door.take(names)
    dsid, agents = GP._game(client, GP.DICE, 3)
    order = GP._order(dsid)
    GP._act(client, dsid, order[0], "bid", {"quantity": 1, "face": 2})
    GP._act(client, dsid, order[1], "liar")
    dnames = _labels(dsid, agents)
    door.take(dnames)
    s = rs.load_session(dsid)
    with patch.object(sessions.asyncio, "sleep", new=AsyncMock()):
        asyncio.run(sessions._remind(dsid, list(agents), s["step_number"], 300.0, True))
    return {"turn": turn, "not_waiting_on_this_player": wrong_player, "reveal": door.take(dnames)}


def scenario_told_when_drawn(client, door):
    """`_tell_when_drawn`: the players the game waits on, with the extra fields it is given."""
    sid, white, black = _duel(client)
    names = _labels(sid, [white, black])
    _duel_move(client, sid, white, "a1")
    door.take(names)
    extra = {"last_action": {"agent_id": "<a>", "action_type": "move"}}
    with patch.object(sessions.asyncio, "sleep", new=AsyncMock()):
        asyncio.run(sessions._tell_when_drawn(sid, [white, black], 1, extra))
    return {"told": door.take(names)}


def scenario_told_when_open(client, door):
    """`_tell_when_open`: the first mover of a dealt game, when its first turn opens."""
    sid, a, b = BG._game(client)
    names = _labels(sid, [a, b])
    door.take(names)
    with patch.object(sessions.asyncio, "sleep", new=AsyncMock()):
        asyncio.run(sessions._tell_when_open(sid, datetime.now(UTC) - timedelta(seconds=5)))
    return {"told": door.take(names)}


SCENARIOS = [scenario_turn_order_hand_over, scenario_simultaneous_start_and_phase_change,
             scenario_dice_reveal_after_the_call, scenario_dice_first_bid_hands_over_to_the_creator, scenario_reminders, scenario_told_when_drawn,
             scenario_told_when_open]


def test_your_turn_frames_of_the_six_call_sites(client, door):
    got = {fn.__name__.removeprefix("scenario_"): fn(client, door) for fn in SCENARIOS}
    if RECORD:
        _store("your_turn_sites", got)
    want = _load("your_turn_sites")
    assert set(got) == set(want)
    for name in want:
        assert got[name] == want[name], f"the your_turn frames of {name} are not what they were"


def test_the_table_has_a_frame_for_every_site():
    """Each site must have fired in the recorded run: a frame carrying what only that site sends."""
    want = _load("your_turn_sites")
    flat = json.dumps(want)
    assert '"reminder": true' in flat                                   # _remind
    assert '"reveal": true' in flat and '"reveal_by"' in flat           # submit_action after a call, and _remind
    assert '"last_action"' in flat                                      # the turn-order hand-over
    assert want["simultaneous_start_and_phase_change"]["start"]         # _start
    assert want["told_when_open"]["told"] and want["told_when_drawn"]["told"]

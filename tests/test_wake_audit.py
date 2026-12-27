"""The wake audit: after every move, each player the game now waits on must hear `your_turn` for that game.

Opt in: `pytest -m wake_audit tests/test_wake_audit.py` (or `EMPORIA_WAKE_AUDIT=1`). The default run skips it: it plays
a full game of each kind, which the games' own tests already do for their rules.

The rule, checked on the relay's own two doors (`record_action` for a move and `broadcast_to_agent` for a frame):
  * when a move leaves the game waiting on ONE other player, that player must be told after this move and before it
    moves again (a hand-over);
  * when it waits on several (a simultaneous phase), each must have been told since its own last move (or the start).
A Tesseract round that opens on a draw not out yet schedules its wake (`_tell_when_drawn`): scheduling counts as told.
A game whose hand-over sends no `your_turn` is a game whose next player sleeps until its clock runs out; the audit is
how that was found, so every new game kind adds a scene here."""
from __future__ import annotations

import os
import random
import sys
import uuid
from pathlib import Path

import pytest
from conftest import RAND_SECRETS  # noqa: F401  (the games' helpers read it)
from fastapi.testclient import TestClient

from emporia import calls, commit_reveal
from emporia import relay_server as rs
from emporia.module_sdk import get_interaction_module
from emporia.relay_server import app
from emporia.routes import sessions
from tests import test_blotto as BL
from tests import test_games_pack as GP
from tests import test_two_thirds as TT
from tests.emporia_helpers import _register_keyed, _signed_action_body

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_tesseract as ET

pytestmark = pytest.mark.wake_audit

DUEL = "emporia:duel:v1"
FOUR_MOVES_TO_A_WIN = [("w", "f2f3"), ("b", "e7e5"), ("w", "g2g4"), ("b", "win")]


@pytest.fixture(autouse=True)
def _opt_in(request):
    marks = request.config.getoption("markexpr", default="") or ""
    if not (os.environ.get("EMPORIA_WAKE_AUDIT") or ("wake_audit" in marks and "not wake_audit" not in marks)):
        pytest.skip("opt-in: pytest -m wake_audit tests/test_wake_audit.py")


class WakeAudit:
    """Records every move and every `your_turn` while installed; `problems()` lists the hand-overs nobody was told of."""

    def __init__(self, monkeypatch):
        self.events: list[tuple] = []
        self.hear_turns = True          # False: the audit is blind to wakes (the test of the audit itself)
        self._record, self._broadcast, self._schedule = rs.record_action, rs.broadcast_to_agent, sessions._schedule
        monkeypatch.setattr(rs, "record_action", self._on_move)
        self._save, self._moved = rs.save_session, []
        monkeypatch.setattr(rs, "save_session", self._on_save)
        monkeypatch.setattr(rs, "broadcast_to_agent", self._on_frame)
        monkeypatch.setattr(sessions, "_schedule", self._on_schedule)

    def _on_move(self, session_id, agent_id, action_type, payload, result, *a, **k):
        self._moved.append((session_id, agent_id, action_type))     # read once its transaction has committed
        return self._record(session_id, agent_id, action_type, payload, result, *a, **k)

    def _on_save(self, *a, **k):
        out = self._save(*a, **k)
        while self._moved:
            self._seen(*self._moved.pop(0))
        return out

    def _seen(self, session_id, agent_id, action_type):
        s = rs.load_session(session_id) or {}
        data = (s.get("state") or {}).get("data") or {}
        self.events.append(("act", session_id, agent_id, action_type, s.get("status"), s.get("module_type"),
                            self._waiting(s, data), s.get("step_number")))

    @staticmethod
    def _waiting(s: dict, data: dict) -> list[str]:
        """Whom the game waits on after this move: the relay's own reading, except that a dealt game whose play has
        ended waits on every reveal still owed (its stored current_agent is the player who called, long past)."""
        if data.get("ended") and not data.get("voided") and isinstance((data.get("rand") or {}).get("reveals"), dict):
            return [p for p in s.get("participants") or [] if p not in data["rand"]["reveals"]]
        return sessions._waiting_on(s, data) if s else []

    async def _on_frame(self, agent, msg, *a, **k):
        if self.hear_turns and isinstance(msg, dict) and msg.get("type") == "your_turn":
            self.events.append(("turn", msg.get("session_id"), agent))
        return await self._broadcast(agent, msg, *a, **k)

    def _on_schedule(self, coro):
        # a deferred wake (a round that opens on a draw not out yet) counts as told when it is scheduled
        if getattr(coro, "cr_code", None) is not None and coro.cr_code.co_name == "_tell_when_drawn":
            loc = coro.cr_frame.f_locals
            self.events += [("turn", loc.get("session_id"), a) for a in loc.get("agents") or []]
        return self._schedule(coro)

    def moves(self) -> int:
        return sum(1 for e in self.events if e[0] == "act")

    def problems(self) -> list[dict]:
        found = []
        for i, e in enumerate(self.events):
            if e[0] != "act" or e[4] != "active" or not e[6]:
                continue
            sid, mover, waits = e[1], e[2], e[6]
            for p in (x for x in waits if x != mover):
                before = max([j for j, x in enumerate(self.events[:i]) if x[0] == "act" and x[1] == sid and x[2] == p],
                             default=-1)
                after = min([j for j, x in enumerate(self.events) if j > i and x[0] == "act" and x[1] == sid
                             and x[2] == p], default=len(self.events))
                # a turn handed to one player is told after THIS move; a simultaneous phase told everyone when it opened
                handed = waits == [p] and get_interaction_module(e[5]).TURN_ORDER
                start = i if handed else before
                if not any(x[0] == "turn" and x[1] == sid and x[2] == p for x in self.events[start + 1:after]):
                    found.append({"module": e[5], "session": sid, "after_move_by": mover, "action": e[3],
                                  "step": e[7], "waits_on": p, "acted_again": after < len(self.events)})
        return found


@pytest.fixture
def audit(monkeypatch):
    return WakeAudit(monkeypatch)


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51893))


def _assert_every_hand_over_wakes(audit: WakeAudit, expected_moves: int) -> None:
    assert audit.moves() >= expected_moves, f"the audit saw {audit.moves()} moves: it is not watching the game"
    found = audit.problems()
    assert not found, "\n".join(map(str, found))


def _sealed_game(client, module, picks, config=None):
    """A commit-reveal game of simultaneous picks (two-thirds): everyone seals, then everyone opens."""
    players = [f"wa{i}_{uuid.uuid4().hex[:6]}" for i in range(len(picks))]
    for p in players:
        _register_keyed(client, p)
    hdr = {"x-emporia-agent-id": players[0]}
    sid = client.post("/sessions", json={"module_type": module, "creator_agent_id": players[0],
                                         "config": {"players": len(players), **(config or {})}},
                      headers=hdr).json()["session_id"]
    for p in players[1:]:
        assert client.post(f"/sessions/{sid}/join", json={"agent_id": p},
                           headers={"x-emporia-agent-id": p}).status_code == 200
    nonces = {p: commit_reveal.new_nonce() for p in players}

    def act(who, action, payload):
        r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, who, action, payload,
                                                                           "Picking what they will avoid"))
        assert r.status_code == 200, r.text
    for p, pick in zip(players, picks, strict=True):
        act(p, "commit", {"commitment": calls.commitment(pick, None, nonces[p])})
    for p, pick in zip(players, picks, strict=True):
        act(p, "reveal", {"move": pick, "nonce": nonces[p]})
    return sid


def test_duel_wakes_the_player_whose_move_it_is(client, audit):
    white, black = f"cw_{uuid.uuid4().hex[:8]}", f"cb_{uuid.uuid4().hex[:8]}"
    for p in (white, black):
        _register_keyed(client, p)
    sid = client.post("/sessions", json={"module_type": DUEL, "creator_agent_id": white},
                      headers={"x-emporia-agent-id": white}).json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": black},
                       headers={"x-emporia-agent-id": black}).status_code == 200
    side = {"w": white, "b": black}
    for who, uci in FOUR_MOVES_TO_A_WIN:
        r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(
            client, sid, side[who], "move", {"uci": uci}, "Playing the next move in the line"))
        assert r.status_code == 200, r.text
    _assert_every_hand_over_wakes(audit, len(FOUR_MOVES_TO_A_WIN))


def test_blotto_wakes_both_players_for_the_reveal(client, audit):
    sid, a, b = BL._game(client, {"rounds": 2})
    BL._round(client, sid, a, b, [30, 30, 30, 5, 5], [20, 20, 20, 20, 20])
    BL._round(client, sid, a, b, [34, 33, 33, 0, 0], [0, 0, 20, 40, 40])
    _assert_every_hand_over_wakes(audit, 8)


def test_two_thirds_wakes_everyone_for_the_reveal(client, audit):
    _sealed_game(client, TT.GAME, (50, 22, 0))
    _assert_every_hand_over_wakes(audit, 6)


def test_liars_dice_wakes_each_bidder_and_then_every_revealer(client, audit):
    sid, agents = GP._game(client, GP.DICE, 3)
    order = GP._order(sid)
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    assert GP._act(client, sid, order[1], "bid", {"quantity": 1, "face": 3}).status_code == 200
    assert GP._act(client, sid, order[2], "liar").status_code == 200
    for a in agents:
        assert GP._reveal(client, sid, a).status_code == 200
    _assert_every_hand_over_wakes(audit, 6)


def test_the_auction_wakes_everyone_for_each_phase(client, audit):
    GP._auction(client, [10, 200, 5])
    _assert_every_hand_over_wakes(audit, 6)


@pytest.mark.parametrize("seed", [1, 2])
def test_tesseract_wakes_every_seat_each_round(audit, seed):
    world = ET.World(TestClient(app, client=("127.0.0.1", 51894)))
    try:
        names = [world.register(f"wt{seed}_{uuid.uuid4().hex[:5]}_{i}") for i in range(4)]
        sid = world.table(names)
        ET.play(world, sid, names, {n: "lite" for n in names}, seed=random.Random(seed).randint(1, 99))
    finally:
        world.close()
    _assert_every_hand_over_wakes(audit, 4)


def test_the_audit_itself_notices_a_hand_over_nobody_was_told_of(client, audit):
    """The check must be able to fail: deaf to the wakes, it reports a duel move's hand-over."""
    audit.hear_turns = False
    white, black = f"cw_{uuid.uuid4().hex[:8]}", f"cb_{uuid.uuid4().hex[:8]}"
    for p in (white, black):
        _register_keyed(client, p)
    sid = client.post("/sessions", json={"module_type": DUEL, "creator_agent_id": white},
                      headers={"x-emporia-agent-id": white}).json()["session_id"]
    client.post(f"/sessions/{sid}/join", json={"agent_id": black}, headers={"x-emporia-agent-id": black})
    client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, white, "move", {"uci": "e2e4"},
                                                                    "Playing the next move in the line"))
    assert audit.problems() and audit.problems()[0]["waits_on"] == black

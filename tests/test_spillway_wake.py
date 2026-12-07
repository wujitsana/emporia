"""The wake after a Spillway move waits for the gate's draw, the served state names the draw the game waits on, Liar's
Dice serves who bids next, and the unattended leave guard finds `pending` where the sealed-phase games serve it."""
import asyncio
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import rand
from emporia import relay_server as rs
from emporia.module_sdk import SessionState, get_interaction_module
from emporia.modules import liars_dice as LD
from emporia.modules import spillway as S
from emporia.relay_server import app
from emporia.routes import sessions
from tests import test_games_pack as GP
from tests.test_spillway import SPILLWAY, _drop, _game, _served

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_tesseract as E


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51262))


@pytest.fixture
def seen(monkeypatch):
    """Records the `your_turn` notices sent at once and the `_tell_when_drawn` wakes scheduled instead of sent."""
    out = type("Seen", (), {"sent": [], "deferred": []})()

    async def bcast(agent, frame):
        if frame.get("type") == "your_turn":
            out.sent.append((agent, frame))

    def schedule(coro):
        if coro.cr_code.co_name == "_tell_when_drawn":
            out.deferred.append(dict(coro.cr_frame.f_locals))
        coro.close()
        return MagicMock()
    monkeypatch.setattr(sessions.rs, "broadcast_to_agent", bcast)
    monkeypatch.setattr(sessions, "_schedule", schedule)
    monkeypatch.setattr(sessions, "_REMINDERS", {})
    return out


# ── 1. the wake waits for the gate's draw ───────────────────────────────────────────────────────────────────

def test_a_hand_over_with_the_gate_unstored_is_told_when_the_draw_is_stored_not_at_once(client, seen):
    sid, agents = _game(client)
    mover = _served(client, sid, agents[0])["state"]["data"]["to_move"]
    other = next(a for a in agents if a != mover)
    seen.sent.clear()
    assert _drop(client, sid, mover, _served(client, sid, mover)["state"]["data"]["open"][0]).status_code == 200
    assert not [a for a, _ in seen.sent if a == other], "told before the gate was drawn"
    assert len(seen.deferred) == 1 and seen.deferred[0]["agents"] == [other]
    s = rs.load_session(sid)
    assert sessions._draw_pending(get_interaction_module(SPILLWAY), SessionState.from_dict(s["state"]))


def test_a_stored_gate_is_no_draw_pending():
    d = {"cols": 6, "rows": 5, "drops": 10, "seats": ["alpha", "beta"], "pending": ["beta"], "ended": None,
         "voided": None, "rand": {"scope": "sess_x", "commits": {}, "round": 5000, "beacon_sig": fake_beacon_sig(5000),
                                  "beacons": {"5000": fake_beacon_sig(5000)}, "reveals": {}}}
    d["opening"] = S._opening_for(d, bytes.fromhex(fake_beacon_sig(5000)))
    d["moves"] = [{"n": 1, "by": d["opening"]["first"], "channel": 1, "row": 1, "gate": None, "round": 5010, "at": ""}]
    st = SessionState(data=d, current_agent="beta", step_number=1, metadata={"participants": ["alpha", "beta"]})
    mod = get_interaction_module(SPILLWAY)
    view = S._view(d)
    if not view["needs_gate"]:
        pytest.skip("opening left one free channel")
    assert sessions._draw_pending(mod, st) is True
    d["rand"]["beacons"]["5010"] = fake_beacon_sig(5010)
    assert sessions._draw_pending(mod, st) is False, "a stored gate is told at once"


def _drawn(monkeypatch, sid, stored_after):
    """Runs `_tell_when_drawn` for the game's next mover; the beacon reads as stored after `stored_after` reads
    (None: never). Returns the notices told and the number of reads."""
    s = rs.load_session(sid)
    pending = SessionState.from_dict(s["state"])
    told, reads = [], []
    mod = get_interaction_module(SPILLWAY)

    async def with_beacon(module, session_id, st):
        reads.append(1)
        if stored_after is not None and len(reads) > stored_after:
            data = {**st.data, "rand": {**st.data["rand"], "beacons": {**st.data["rand"]["beacons"],
                    str(mod.beacon_round(st)): fake_beacon_sig(mod.beacon_round(st))}}}
            return SessionState(data=data, current_agent=st.current_agent, step_number=st.step_number, metadata=st.metadata)
        return pending

    async def bcast(agent, frame):
        told.append((agent, len(reads), frame))
    monkeypatch.setattr(sessions, "_with_beacon", with_beacon)
    monkeypatch.setattr(sessions.rs, "broadcast_to_agent", bcast)
    monkeypatch.setattr(sessions.asyncio, "sleep", AsyncMock())
    asyncio.run(sessions._tell_when_drawn(sid, [s["current_agent"]], s["step_number"], {"last_action": {}}))
    return told, len(reads)


def test_the_wake_is_sent_after_the_beacon_is_stored(client, monkeypatch):
    sid, agents = _game(client)
    mover = _served(client, sid, agents[0])["state"]["data"]["to_move"]
    assert _drop(client, sid, mover, _served(client, sid, mover)["state"]["data"]["open"][0]).status_code == 200
    told, reads = _drawn(monkeypatch, sid, stored_after=2)
    assert [t[0] for t in told] == [rs.load_session(sid)["current_agent"]] and told[0][1] == 3 and told[0][2]["type"] == "your_turn"


def test_a_beacon_that_never_comes_still_tells_after_the_tries(client, monkeypatch):
    sid, agents = _game(client)
    mover = _served(client, sid, agents[0])["state"]["data"]["to_move"]
    assert _drop(client, sid, mover, _served(client, sid, mover)["state"]["data"]["open"][0]).status_code == 200
    told, reads = _drawn(monkeypatch, sid, stored_after=None)
    assert len(told) == 1 and reads == sessions.FIRST_MOVER_TRIES


def test_the_reminder_is_still_scheduled_for_a_deferred_hand_over(client, monkeypatch):
    names = []
    monkeypatch.setattr(sessions, "_remind_later", lambda sid, agents, step, data, reveal=False: names.append(list(agents)))
    sid, agents = _game(client)
    mover = _served(client, sid, agents[0])["state"]["data"]["to_move"]
    monkeypatch.setattr(sessions, "_schedule", lambda c: (c.close(), MagicMock())[1])
    assert _drop(client, sid, mover, _served(client, sid, mover)["state"]["data"]["open"][0]).status_code == 200
    assert [a for a in agents if a != mover] in names


# ── 2. the served state names the draw ──────────────────────────────────────────────────────────────────────

def test_the_served_draw_names_the_round_its_due_time_and_whether_it_is_stored(client):
    sid, agents = _game(client)
    d = _served(client, sid, agents[0])["state"]["data"]
    assert set(d["draw"]) == {"round", "due_at", "stored", "beacon"}
    assert d["draw"]["round"] == d["gate_round"] and d["draw"]["stored"] is d["gate_ready"]
    assert d["draw"]["due_at"] == d["gate_at"] == datetime.fromtimestamp(rand.round_time(d["gate_round"]), UTC).isoformat()
    assert {"gate_ready", "gate_at", "gate_round", "to_move", "open"} <= set(d), "2.1.1 clients read these"


def test_before_the_opening_is_drawn_the_draw_names_the_opening_round():
    data = {"seats": ["alpha", "beta"], "opening": None, "moves": [], "ended": None, "voided": None,
            "rand": {"scope": "sess_x", "round": 7000, "beacon_sig": None, "beacons": {}}}
    out = S.SpillwayModule().derived(data)
    assert set(out) == {"draw"} and out["draw"]["round"] == 7000 and out["draw"]["stored"] is False
    assert out["draw"]["due_at"] == datetime.fromtimestamp(rand.round_time(7000), UTC).isoformat()
    data["ended"] = {"how": "x"}
    assert S.SpillwayModule().derived(data) == {}, "nothing is waited on once the game is over"


# ── 3. Liar's Dice serves who bids next ─────────────────────────────────────────────────────────────────────

def _dice_data(bids=()):
    seats = ["alpha", "beta"]
    for i in range(200):
        scope = f"sess_{i}"
        sig = bytes.fromhex(fake_beacon_sig(5000))
        if LD.turn_order(scope, sig, seats)[0] == "beta":
            return {"seats": seats, "players": 2, "dice": 5, "ones_wild": True, "bids": list(bids), "ended": None, "voided": None,
                    "rand": {"scope": scope, "round": 5000, "beacon_sig": fake_beacon_sig(5000)}}
    raise AssertionError("no scope put seat two first")


def test_liars_dice_serves_to_move_while_the_game_runs_from_the_same_helper_as_private():
    data = _dice_data()
    mod = LD.LiarsDiceModule()
    assert mod.derived(data)["to_move"] == "beta", "the draw named seat two"
    data["bids"] = [{"by": "beta", "quantity": 1, "face": 2}]
    assert mod.derived(data)["to_move"] == "alpha"
    sig = bytes.fromhex(fake_beacon_sig(5000))
    priv = mod.private(data, data["rand"]["scope"], 0, sig, b"\x01" * 32, {})
    assert priv["to_move"] == mod.derived(data)["to_move"]
    data["ended"] = {"how": "liar"}
    assert "to_move" not in mod.derived(data) and "to_move" not in mod.private(data, data["rand"]["scope"], 0, sig, b"\x01" * 32, {})


def test_the_leave_guard_reads_the_served_to_move_for_liars_dice(monkeypatch):
    from emporia import mcp_server as m
    data = {**_dice_data(), **LD.LiarsDiceModule().derived(_dice_data())}
    session = {"status": "active", "module_type": "emporia:liars-dice:v1", "participants": ["alpha", "beta"],
               "current_agent": "alpha", "state": {"current_agent": "alpha", "data": data}}

    class R:
        status_code = 200

        def json(self):
            return session
    calls = []
    monkeypatch.setattr(m, "_unattended_origin", lambda: True)
    monkeypatch.setattr(m, "_bearer_request", lambda method, url, **k: calls.append(method) or R())
    out = m.leave_session("s1", agent_id="alpha")      # seat one is current_agent, but the draw named seat two first
    assert out["success"] is False and "Not now" in out["error"] and calls == ["get"]


# ── the guard's `pending` is in the served state of the sealed-phase games ──────────────────────────────────

def test_the_auction_serves_pending_where_the_guard_reads_it(client):
    sid, agents = GP._game(client, GP.AUCTION, 3, {"spread": 10})
    assert _served(client, sid, agents[0])["state"]["data"]["pending"] == agents
    GP._bid(client, sid, agents[0], 10)
    assert _served(client, sid, agents[0])["state"]["data"]["pending"] == agents[1:]


def test_tesseract_serves_pending_where_the_guard_reads_it():
    world = E.World(TestClient(rs.app, client=("127.0.0.1", 51781)))
    try:
        tag = uuid.uuid4().hex[:6]
        names = [world.register(f"sw{tag}_{i}") for i in range(3)]
        sid = world.table(names)
        d = world.client.get(f"/sessions/{sid}", headers={"x-emporia-agent-id": names[0]}).json()["state"]["data"]
        assert sorted(d["pending"]) == sorted(names)
    finally:
        world.close()

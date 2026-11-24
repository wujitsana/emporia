"""A public beacon round the relay cannot read yet is waited for, never a reason to void a game (live 11-24: 3 of 18
games were voided that way). The sweep asks again, the players' clocks stand still while the relay waits, and only a
round lost for hours (`rand_game.BEACON_GIVE_UP_S`) ends a game, as a void that says why."""
import asyncio
import random
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import rand, rand_game
from emporia import relay_server as rs
from emporia.game_kit import clock
from emporia.module_sdk import SessionState
from emporia.relay_server import app
from emporia.routes import beacon as beacon_route
from emporia.routes.sessions import sweep_service_deadlines
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_tesseract as E
from tests.test_spillway import _drop, _game, _gated, _play, _served


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51243))


def _sweep():
    asyncio.run(sweep_service_deadlines())


def _edit(sid, fn):
    """Rewrite a stored game's data with `fn(data)`, as the relay would have stored it."""
    s = rs.load_session(sid)
    fn(s["state"]["data"])
    rs.save_session(session_id=sid, module_type=s["module_type"], config=s["config"], payment_rules=s["payment_rules"],
                    state=SessionState.from_dict(s["state"]), current_agent=s["current_agent"],
                    step_number=s["step_number"], status="active", participants=s["participants"],
                    created_at=s["created_at"], updated_at=datetime.now(UTC).isoformat())


def _after_one_drop_with_unread_gate(client, monkeypatch, overdue_rounds=20, idle_s=700):
    """A Spillway game after its first drop whose next gate round is published but unreadable, the mover's clock
    already past its limit by the time the relay looks (the wait ate it)."""
    sid, agents = _game(client)
    _, mover, d = _gated(client, sid, agents[0])
    assert _drop(client, sid, mover, d["open"][0]).status_code == 200
    named = rand.round_at(time.time()) - overdue_rounds
    def stale(data):
        data["moves"][0]["round"] = named
        data["turn_started_at"] = (datetime.now(UTC) - timedelta(seconds=idle_s)).isoformat()
    _edit(sid, stale)
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None if rnd == named else fake_beacon_sig(rnd))
    return sid, agents, mover, named


def test_a_game_waits_for_an_unread_beacon_round_and_then_completes(client, monkeypatch):
    sid, agents, mover, named = _after_one_drop_with_unread_gate(client, monkeypatch)
    other = agents[1] if mover == agents[0] else agents[0]
    for _ in range(3):                        # several sweeps while drand is out of reach: the game waits
        _sweep()
        s = rs.load_session(sid)
        assert s["status"] == "active", "the game was thrown away for a round it could not read"
    data = s["state"]["data"]
    assert s["state"]["metadata"]["beacon_wait"][str(named)] > time.time() - 30
    assert clock.time_left(data, "move_time_limit_s", "turn_started_at") > data["move_time_limit_s"] - 60, \
        "the player's clock ran while the relay waited"
    monkeypatch.setattr(beacon_route, "signature", fake_beacon_sig)       # the round is readable at last
    _sweep()
    assert rs.load_session(sid)["status"] == "active"
    served = _served(client, sid, other)["state"]["data"]
    assert served["gate_ready"] is True and served["to_move"] == other
    s = _play(client, sid, agents, random.Random(3))
    assert s["status"] == "completed" and s["outcome"]["termination"] in ("four", "threes", "level", "coin")


def test_the_players_clock_still_runs_once_the_round_is_read(client, monkeypatch):
    sid, agents, mover, named = _after_one_drop_with_unread_gate(client, monkeypatch)
    _sweep()
    monkeypatch.setattr(beacon_route, "signature", fake_beacon_sig)
    _edit(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
    _sweep()
    assert rs.load_session(sid)["state"]["metadata"]["clock_end"]["termination"] == "timeout"


def test_a_round_lost_for_hours_ends_the_game_with_a_stated_reason(client, monkeypatch):
    lost_rounds = rand_game.BEACON_GIVE_UP_S // rand.PERIOD_S + 100
    sid, agents, mover, named = _after_one_drop_with_unread_gate(client, monkeypatch, overdue_rounds=lost_rounds)
    _sweep()
    s = rs.load_session(sid)
    assert s["status"] == "completed"
    end = s["state"]["metadata"]["clock_end"]
    assert end["termination"] == "void" and end["winner"] is None and end["beacon_lost"] == named
    assert f"drand round {named}" in end["reason"] and "6 hours" in end["reason"]
    assert _served(client, sid, agents[0])["outcome"]["reason"] == end["reason"]


def test_a_round_overdue_by_less_than_the_bound_is_still_waited_for(client, monkeypatch):
    sid, agents, mover, named = _after_one_drop_with_unread_gate(
        client, monkeypatch, overdue_rounds=(rand_game.BEACON_GIVE_UP_S // rand.PERIOD_S) - 200)
    _sweep()
    assert rs.load_session(sid)["status"] == "active"


def test_the_failed_lookup_is_asked_for_less_often_as_the_round_ages():
    now = time.time()
    young, hour, day = (beacon_route.miss_ttl(rand.round_at(now - s), now) for s in (60, 1800, 7200))
    assert young == beacon_route.MISS_TTL_S < hour < day


# ── Tesseract: the clock is derived from the stored actions, so the wait is a stored mark ────────────────────

@pytest.fixture
def w():
    world = E.World(TestClient(app, client=("127.0.0.1", 51781)))
    yield world
    world.close()


def test_a_tesseract_table_waits_for_its_unread_first_round_and_its_clock_starts_when_it_is_read(w, monkeypatch):
    names = [w.register(f"bw{i}_{random.randrange(10**6)}") for i in range(3)]
    sid = w.table(names)
    w.clock.advance(20)
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None)
    limit = int(w.state(sid)["state"]["data"]["move_time_limit_s"])
    for _ in range(3):
        w.clock.advance(limit + 25)           # longer than a move's limit each time: the old rule voided here
        w.sweep()
        assert w.state(sid)["status"] == "active"
    mark = rand_game.wait_mark(w.state(sid)["state"]["data"], w.state(sid)["state"]["data"]["rand"]["round"])
    assert mark == w.clock.t
    monkeypatch.setattr(beacon_route, "signature", E.fake_beacon_sig)
    w.sweep()
    fl = w.flow(sid)
    assert w.state(sid)["status"] == "active" and fl["phase"] == "seal" and fl["epoch"] == 1
    assert fl["deadline"] == mark + limit, "the seal phase starts when the relay could read the round"


def test_a_tesseract_table_whose_round_is_lost_ends_with_a_stated_reason(w, monkeypatch):
    names = [w.register(f"bl{i}_{random.randrange(10**6)}") for i in range(3)]
    sid = w.table(names)
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None)
    w.clock.advance(rand_game.BEACON_GIVE_UP_S + 600)
    w.sweep()
    s = w.state(sid)
    end = s["state"]["metadata"]["clock_end"]
    assert s["status"] == "completed" and end["termination"] == "void" and "6 hours" in end["reason"]

"""2.1.0 clients verify a game by replaying its signed moves and requiring the replay to equal the stored `data`.
Whatever the relay adds to a game on its own (a clock end, a wait for a beacon round, a repair of an old end) therefore
goes to `metadata`, never `data` (review 11-24, finding 1). These tests run `verify_game` (the 2.1.0 check, unchanged
in `verify.py`) on games the sweep ended, games that waited for a round, and games `beacon_resettle` settled."""
import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import rand_game, beacon, beacon_resettle, rand
from emporia import relay_server as rs
from emporia.module_sdk import MODULE_REGISTRY, SessionState
from emporia.relay_server import app
from emporia.routes import beacon as beacon_route
from emporia.routes.sessions import sweep_service_deadlines
from emporia.routes.sessions.finish import _store_clock_end
from tests.emporia_helpers import edit_session_data as _edit
from tests.test_spillway import _drop, _fake_or_real, _game, _gated, _record
from emporia.verify import verify_game
from emporia import relay_state


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(beacon, "verify", _fake_or_real)
    return TestClient(app, client=("127.0.0.1", 51244))


def _sweep():
    asyncio.run(sweep_service_deadlines())


def _verdict(client, sid, agents):
    report = verify_game(**_record(client, sid, *agents))
    bad = [f for f in report["findings"] if f["status"] == "fail"]
    return report["verdict"], bad


def _replayed_equals_stored(client, sid, agents):
    """The property 2.1.0 checks: the `replay` finding is ok (it compares stored `data` with the replayed one).
    A game still running has no result yet, so it is checked without one."""
    a, b = agents
    hdr = {"x-emporia-agent-id": a}
    record = {
        "session": client.get(f"/sessions/{sid}", headers=hdr).json(),
        "log": client.get(f"/sessions/{sid}/audit", headers=hdr).json()["chain"],
        "public_keys": {x: client.get(f"/agents/{x}", headers=hdr).json()["public_key_hex"] for x in (a, b)},
        "receipts": [], "relay_key": client.get("/health").json()["relay_public_key"], "relay_verdict": None}
    report = verify_game(**record)
    return next(f for f in report["findings"] if f["check"] == "replay")["status"] == "ok"


def _stale_one_drop_game(client):
    sid, agents = _game(client)
    _, mover, d = _gated(client, sid, agents[0])
    assert _drop(client, sid, mover, d["open"][0]).status_code == 200
    return sid, agents, mover


def test_a_game_the_sweep_ended_on_the_clock_still_verifies_and_its_data_is_the_moves_board(client):
    sid, agents, mover = _stale_one_drop_game(client)
    before = rs.load_session(sid)["state"]["data"]
    _edit(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
    _sweep()
    s = rs.load_session(sid)
    assert s["status"] == "completed"
    assert s["state"]["metadata"]["clock_end"]["termination"] == "timeout"
    assert "clock_end" not in s["state"]["data"] and s["state"]["data"]["pending"] == before["pending"]
    assert _replayed_equals_stored(client, sid, agents)
    verdict, bad = _verdict(client, sid, agents)
    # 2.1.3 (review finding 1): the clock end is the relay's word (nothing a player signed says who ran out of time),
    # so an honest timeout reads unverified, never ok; nothing fails
    assert verdict == "unverified" and not bad, bad


def test_a_game_that_waited_for_a_round_and_then_ended_on_the_clock_still_verifies(client, monkeypatch):
    sid, agents, mover = _stale_one_drop_game(client)
    named = rs.load_session(sid)["state"]["data"]["moves"][0]["round"]       # as the mover signed it, not edited
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None if rnd == named else fake_beacon_sig(rnd))
    monkeypatch.setattr(beacon, "available", lambda rnd, now=None: True)     # published, only the relay cannot read it
    _edit(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
    before = rs.load_session(sid)["state"]["data"]
    for _ in range(2):
        _sweep()
    s = rs.load_session(sid)
    assert s["status"] == "active" and "beacon_wait" not in s["state"]["data"]
    assert {k: v for k, v in s["state"]["data"].items() if k != "turn_started_at"} == \
        {k: v for k, v in before.items() if k != "turn_started_at"}, "the wait writes nothing to the board but a start time"
    assert s["state"]["metadata"]["beacon_wait"][str(named)] > time.time() - 30
    monkeypatch.setattr(beacon_route, "signature", fake_beacon_sig)
    _edit(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
    _sweep()
    assert rs.load_session(sid)["status"] == "completed"
    verdict, bad = _verdict(client, sid, agents)
    assert verdict == "unverified" and not bad, bad       # 2.1.3 (review finding 1): a clock end is the relay's word


def test_a_game_beacon_resettle_settled_keeps_its_end_in_metadata_and_nothing_in_data(client):
    # (the stale round is written into the stored moves by hand, so no verify can follow: the honest game below is the verify case)
    sid, agents, mover = _stale_one_drop_game(client)
    named = rand.round_at(time.time()) - int(rand_game.BEACON_GIVE_UP_S // rand.PERIOD_S) - 1000   # lost: past give-up
    def stale(data):
        data["moves"][0]["round"] = named
        data["turn_started_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    _edit(sid, stale)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # as the first 2.1.0 relay left it: completed, no stored end
        conn.execute("UPDATE sessions SET status = 'completed' WHERE session_id = ?", (sid,))
    assert beacon_resettle.settle()["stored"] >= 1      # the suite shares one database: other games may settle too
    s = rs.load_session(sid)
    assert s["state"]["metadata"]["clock_end"] and "clock_end" not in s["state"]["data"]


def test_an_honestly_finished_game_settled_by_resettle_still_verifies(client):
    import random

    from tests.test_spillway import _play
    for seed in range(1, 40):
        sid, agents = _game(client, {"drops": 4})
        _play(client, sid, agents, random.Random(seed))
        if len(rs.load_session(sid)["state"]["data"]["moves"]) >= 6:
            break
    assert rs.load_session(sid)["status"] == "completed"
    before = rs.load_session(sid)["state"]["data"]
    beacon_resettle.settle()
    s = rs.load_session(sid)
    assert s["state"]["data"] == before, "the repair writes nothing to the board"
    verdict, bad = _verdict(client, sid, agents)
    assert verdict == "ok", bad


@pytest.mark.parametrize("module_type", sorted(m for m, c in MODULE_REGISTRY.items() if c.USES_RAND and c.TIMED))
def test_the_clock_end_changes_nothing_in_the_stored_data(module_type):
    from emporia.module_sdk import get_interaction_module
    data = {"players": 2, "pending": ["a"], "turn_started_at": "2026-01-01T00:00:00+00:00", "rand": {"round": 5}}
    state = SessionState(data=data, current_agent="a", step_number=3, metadata={"participants": ["a", "b"]})
    sid = "sess_vse_" + module_type
    rs.save_session(session_id=sid, module_type=module_type, config={}, payment_rules={}, state=state,
                    current_agent="a", step_number=3, status="completed", participants=["a", "b"],
                    created_at=datetime.now(UTC).isoformat(), updated_at=datetime.now(UTC).isoformat())
    end = {"termination": "timeout", "winner": "b", "outcome_type": "won", "reason": "x"}
    stored = _store_clock_end(sid, state, end)
    assert stored["data"] == data
    again = SessionState.from_dict(rs.load_session(sid)["state"])
    assert get_interaction_module(module_type).is_terminal(again) == (True, end)


def test_the_sweep_skips_a_game_a_move_changed_while_it_fetched_a_round(client, monkeypatch):
    """Review 11-24, finding 3: the end was computed on the state read before the beacon fetch."""
    from emporia.routes.sessions import sweeps
    sid, agents, mover = _stale_one_drop_game(client)
    _edit(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
    real = sweeps._with_beacon

    async def a_move_lands(module, session_id, state):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE sessions SET step_number = step_number + 1 WHERE session_id = ?", (session_id,))
        return await real(module, session_id, state)
    monkeypatch.setattr(sweeps, "_with_beacon", a_move_lands)
    _sweep()
    assert rs.load_session(sid)["status"] == "active" and "clock_end" not in rs.load_session(sid)["state"]["metadata"]
    monkeypatch.setattr(sweeps, "_with_beacon", real)
    _sweep()
    assert rs.load_session(sid)["status"] == "completed"


def test_a_move_is_refused_once_the_game_is_no_longer_active(client):
    from emporia.routes.sessions.action import _step_still
    sid, agents, mover = _stale_one_drop_game(client)
    step = rs.load_session(sid)["step_number"]
    assert _step_still(sid, step)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET status = 'completed' WHERE session_id = ?", (sid,))
    assert not _step_still(sid, step)


def test_the_backstop_answers_an_ended_game_as_ended_and_a_changed_step_as_another_move(client):
    """O8: the row changes between the check and the save. Without the fix both answers were the 409 "Another move
    landed first" text; the 400 / "Session not active" assertions fail."""
    from fastapi import HTTPException
    from emporia.routes.sessions.action import _require_step_still
    sid, agents, mover = _stale_one_drop_game(client)
    step = rs.load_session(sid)["step_number"]
    _require_step_still(sid, step)                                  # nothing changed: no refusal
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET step_number = step_number + 1 WHERE session_id = ?", (sid,))
    with pytest.raises(HTTPException) as e:
        _require_step_still(sid, step)
    assert e.value.status_code == 409 and e.value.detail.startswith("Another move landed first")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET status = 'completed' WHERE session_id = ?", (sid,))
    with pytest.raises(HTTPException) as e:
        _require_step_still(sid, step)
    assert e.value.status_code == 400 and e.value.detail == "Session not active: completed"

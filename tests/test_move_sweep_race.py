"""O19: a move and the deadline sweep really crossing. The move route awaits `_with_beacon` after it read the game and
before it checks the step and saves; the patched seam below makes the clock stale and runs the whole sweep there, so
the sweep ends the game while the move is in flight. The move must then be told the game ended (O8), and the stored
row must be the sweep's end, which `verify_game` accepts."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import beacon
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes.sessions import action as action_mod, sweep_service_deadlines
from tests.test_beacon_wait import _edit
from tests.test_spillway import _drop, _fake_or_real, _gated
from tests.test_verify_safe_ends import _replayed_equals_stored, _stale_one_drop_game, _verdict


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(beacon, "verify", _fake_or_real)
    return TestClient(app, client=("127.0.0.1", 51245))


def test_a_move_in_flight_when_the_sweep_ends_the_game_is_told_so_and_the_sweeps_end_stands(client, monkeypatch):
    sid, agents, first = _stale_one_drop_game(client)
    _, mover, d = _gated(client, sid, agents[0])
    before = rs.load_session(sid)["state"]["data"]
    real, swept = action_mod._with_beacon, []

    async def sweep_lands_first(module, session_id, state):
        _edit(session_id, lambda data: data.__setitem__(
            "turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
        swept.append(await sweep_service_deadlines())
        return await real(module, session_id, state)
    monkeypatch.setattr(action_mod, "_with_beacon", sweep_lands_first)

    r = _drop(client, sid, mover, d["open"][0])
    assert swept and swept[0]["game_timeouts"] >= 1, "the sweep did not end the game inside the move"
    assert r.status_code == 400 and r.json()["detail"] == "Session not active: completed", r.text   # 409 before O8
    s = rs.load_session(sid)
    assert s["status"] == "completed" and s["state"]["metadata"]["clock_end"]["termination"] == "timeout"
    assert s["state"]["data"] == before and len(s["state"]["data"]["moves"]) == 1      # the move left no mark
    assert _replayed_equals_stored(client, sid, agents)
    verdict, bad = _verdict(client, sid, agents)
    assert verdict == "ok", bad

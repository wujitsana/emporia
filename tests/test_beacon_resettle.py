"""The one-time settle of games that finished before 2.1.1 (`beacon_resettle`): a table whose rounds are all stored gets
its real result stored (and its ledger rows), a game the move clock voided says so, and everything else is left alone."""
import json
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_tesseract as E

from emporia import beacon_resettle, rand
from emporia import relay_server as rs
from emporia.module_sdk import SessionState, get_interaction_module
from tests.test_beacon_wait import _edit
from tests.test_spillway import _drop, _game, _gated


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51244))


def _complete(sid):
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("UPDATE sessions SET status = 'completed' WHERE session_id = ?", (sid,))


def _end(sid):
    return rs.load_session(sid)["state"]["metadata"].get("clock_end")


def _data(sid):
    return rs.load_session(sid)["state"]["data"]


def _tesseract_rows(sid):
    with rs.DB_LOCK, rs.get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tesseract_results WHERE session_id = ?", (sid,))]


def test_a_finished_table_with_all_its_rounds_gets_its_win_and_ledger_rows_once():
    w = E.World(TestClient(rs.app, client=("127.0.0.1", 51781)))
    try:
        tag = uuid.uuid4().hex[:6]
        names = [w.register(f"rs{tag}_{i}") for i in range(3)]
        sid = w.table(names)
        sess = E.play(w, sid, names, {n: "lite" for n in names}, seed=3, say=True)
        assert sess["status"] == "completed"
        # as a table finished by the old code was left: no stored end, and no ledger rows (its void was recorded)
        assert not _end(sid)
        win = get_interaction_module(rs.load_session(sid)["module_type"]).is_terminal(SessionState.from_dict(rs.load_session(sid)["state"]))[1]
        with rs.DB_LOCK, rs.get_db() as conn:
            conn.execute("DELETE FROM tesseract_results WHERE session_id = ?", (sid,))
        assert _tesseract_rows(sid) == []
        counts = beacon_resettle.settle()
        # it stores an end for every finished game without one; `differs` counts only those that read otherwise before
        assert counts["stored"] >= 1 and 0 <= counts["differs"] <= counts["stored"]
        stored = _end(sid)
        assert stored["termination"] == "table" and stored["winner"]
        assert stored["winner"] == win["winner"]
        rows = _tesseract_rows(sid)
        assert len(rows) == 3 and sum(r["won"] for r in rows) == 1
        again = beacon_resettle.settle()
        assert again["stored"] == 0
        assert _end(sid) == stored and len(_tesseract_rows(sid)) == 3
    finally:
        w.close()


def test_a_game_the_move_clock_voided_reads_as_that_and_not_as_a_lost_beacon(client):
    sid, agents = _game(client)
    _, mover, d = _gated(client, sid, agents[0])
    assert _drop(client, sid, mover, d["open"][0]).status_code == 200
    named = rand.round_at(time.time()) - 8000       # published long ago, never read: over six hours overdue

    def stale(data):
        data["moves"][0]["round"] = named
        data["turn_started_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    _edit(sid, stale)
    _complete(sid)
    beacon_resettle.settle()
    end = _end(sid)
    assert end["termination"] == "void" and "beacon_lost" not in end
    assert end["reason"] == beacon_resettle.HISTORY_REASON
    state = SessionState.from_dict(rs.load_session(sid)["state"])
    assert get_interaction_module(rs.load_session(sid)["module_type"]).is_terminal(state) == (True, end)
    line = json.loads((rs.DATABASE_PATH.parent / beacon_resettle.LOG_NAME).read_text().splitlines()[-1])
    assert line["session_id"] == sid and line["now"] == "void"
    assert beacon_resettle.settle()["stored"] == 0


def test_a_game_with_a_stored_end_and_a_game_without_the_beacon_are_untouched(client):
    sid, agents = _game(client)
    _, mover, d = _gated(client, sid, agents[0])
    assert _drop(client, sid, mover, d["open"][0]).status_code == 200
    kept = {"winner": None, "outcome_type": "draw", "termination": "void", "reason": "kept"}
    _edit(sid, lambda data: data.update(clock_end=kept))
    _complete(sid)
    chess = rs.load_session(sid)
    other = "chess_" + uuid.uuid4().hex[:8]
    rs.save_session(session_id=other, module_type="chess", config={}, payment_rules={}, state=SessionState(
        data={"no": "end"}, current_agent=chess["current_agent"], step_number=1, metadata={}), current_agent=chess["current_agent"],
        step_number=1, status="completed", participants=chess["participants"], created_at=chess["created_at"],
        updated_at=chess["updated_at"])
    before = (rs.load_session(sid)["state"], rs.load_session(other)["state"])
    beacon_resettle.settle()
    assert (rs.load_session(sid)["state"], rs.load_session(other)["state"]) == before


def test_a_voided_game_whose_round_was_read_later_is_not_turned_into_a_loss_on_time(client, monkeypatch):
    from conftest import fake_beacon_sig

    from emporia.routes import beacon as beacon_route
    sid, agents = _game(client)
    _, mover, d = _gated(client, sid, agents[0])
    assert _drop(client, sid, mover, d["open"][0]).status_code == 200
    named = rand.round_at(time.time()) - 20        # published minutes ago and in the cache now (a replay read it)

    def stale(data):
        data["moves"][0]["round"] = named
        data["turn_started_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    _edit(sid, stale)
    _complete(sid)
    monkeypatch.setattr(beacon_route, "cached", fake_beacon_sig)
    beacon_resettle.settle()
    end = _end(sid)
    assert end["termination"] == "void" and end["winner"] is None
    assert end["reason"] == beacon_resettle.HISTORY_REASON

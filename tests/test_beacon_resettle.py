"""The one-time settle of games that finished before 2.1.1 (`beacon_resettle`): a table whose rounds are all stored gets
its real result stored (and its ledger rows), a game the move clock voided says so, and everything else is left alone.

Played under the real round rules on the test beacon (`tests/beacon_chain.py`): the games are played and left on the
chain's clock, and a round is in the relay's cache only when the relay read it."""
import dataclasses
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import beacon_resettle, rand_game
from emporia import relay_server as rs
from emporia.module_sdk import SessionState, get_interaction_module
from emporia.routes import beacon as beacon_route
from emporia import relay_state
from tests import beacon_chain as BC
from tests.test_beacon_contract import Relay
from tests.emporia_helpers import edit_session_data as _edit
from tests.test_beacon_wait import _after_one_drop

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51244))


def _complete(sid):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET status = 'completed' WHERE session_id = ?", (sid,))


def _end(sid):
    return rs.load_session(sid)["state"]["metadata"].get("clock_end")


def _tesseract_rows(sid):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tesseract_results WHERE session_id = ?", (sid,))]


def _rules_outcome(sid):
    s = rs.load_session(sid)
    return get_interaction_module(s["module_type"]).is_terminal(SessionState.from_dict(s["state"]))[1]


def _step_one_pushes(t, s):
    """As the driver's Tesseract step, but two seats seal real pushes in different channels: points come from a seat's
    own pushes (plus or minus, by its secret target), so all-empty tables always tie, one pusher ties the other two
    whenever it loses points, and with two pushers a tie needs two equal scores."""
    for i, p in enumerate(t.agents):
        if "sealed" in t.tool(p, "commit_move", t.sid, {"push": ({"XYZ>XY": 4}, {"XY>X": -4}, {})[min(i, 2)]}, BC.WHY):
            return True
    for p in t.agents:
        got = t.tool(p, "reveal_move", t.sid, BC.WHY)
        if "opened" in got or "revealed" in got:
            return True
        t.last = got
    return None


def _won_table(chain):
    """A Tesseract table played to its end through the agents' tools, one with a single winner (a tie is played
    again: the secrets are random)."""
    relay = Relay(chain)
    game = dataclasses.replace(BC.GAMES["emporia:tesseract:v1"], step=_step_one_pushes)
    for _ in range(3):
        table = relay.table(game).open().deal()
        assert table.play()["status"] == "completed"
        if _rules_outcome(table.sid)["winner"]:
            return table.sid
    raise AssertionError("three tables in a row ended in a tie")


def test_a_finished_table_with_all_its_rounds_gets_its_win_and_ledger_rows_once(beacon_chain):
    sid = _won_table(beacon_chain)
    # as a table finished by the old code was left: no stored end, and no ledger rows (its void was recorded). Today's
    # code stores the end at the finish, so the test takes it out, as it takes out the rows below.
    s = rs.load_session(sid)
    s["state"]["metadata"].pop("clock_end", None)
    rs.save_session(session_id=sid, module_type=s["module_type"], config=s["config"], payment_rules=s["payment_rules"],
                    state=SessionState.from_dict(s["state"]), current_agent=s["current_agent"],
                    step_number=s["step_number"], status=s["status"], participants=s["participants"],
                    created_at=s["created_at"], updated_at=s["updated_at"])
    assert not _end(sid)
    win = _rules_outcome(sid)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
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


def test_a_game_the_move_clock_voided_reads_as_that_and_not_as_a_lost_beacon(client, beacon_chain):
    sid, agents, mover, named = _after_one_drop(client, beacon_chain)
    beacon_chain.withhold(named)                        # never read
    beacon_chain.advance(rand_game.BEACON_GIVE_UP_S + 3600)   # published long ago: past the lost-round wait, the mover idle
    _complete(sid)
    beacon_resettle.settle()
    end = _end(sid)
    assert end["termination"] == "void" and "beacon_lost" not in end
    assert end["reason"] == beacon_resettle.HISTORY_REASON
    state = SessionState.from_dict(rs.load_session(sid)["state"])
    assert get_interaction_module(rs.load_session(sid)["module_type"]).is_terminal(state) == (True, end)
    line = json.loads((relay_state.DATABASE_PATH.parent / beacon_resettle.LOG_NAME).read_text().splitlines()[-1])
    assert line["session_id"] == sid and line["now"] == "void"
    assert beacon_resettle.settle()["stored"] == 0


def test_a_game_with_a_stored_end_and_a_game_without_the_beacon_are_untouched(client, beacon_chain):
    sid, agents, mover, named = _after_one_drop(client, beacon_chain)
    kept = {"winner": None, "outcome_type": "draw", "termination": "void", "reason": "kept"}
    _edit(sid, lambda data: data.update(clock_end=kept))
    _complete(sid)
    duel = rs.load_session(sid)
    other = "duel_" + uuid.uuid4().hex[:8]
    rs.save_session(session_id=other, module_type="duel", config={}, payment_rules={}, state=SessionState(
        data={"no": "end"}, current_agent=duel["current_agent"], step_number=1, metadata={}), current_agent=duel["current_agent"],
        step_number=1, status="completed", participants=duel["participants"], created_at=duel["created_at"],
        updated_at=duel["updated_at"])
    before = (rs.load_session(sid)["state"], rs.load_session(other)["state"])
    beacon_resettle.settle()
    assert (rs.load_session(sid)["state"], rs.load_session(other)["state"]) == before


def test_a_voided_game_whose_round_was_read_later_is_not_turned_into_a_loss_on_time(client, beacon_chain):
    sid, agents, mover, named = _after_one_drop(client, beacon_chain)
    beacon_chain.advance(86_400)                        # the mover idle for a day
    assert beacon_route.signature(named)                # read later (a replay read it): in the relay's cache now
    _complete(sid)
    beacon_resettle.settle()
    end = _end(sid)
    assert end["termination"] == "void" and end["winner"] is None
    assert end["reason"] == beacon_resettle.HISTORY_REASON

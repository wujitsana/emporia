"""RANK9 (2.1.3): a restart does not time a seat out for the relay's own downtime. A move deadline that passed while the
relay was down does not end its table inside the grace after start (the smaller of two minutes and one move limit), ends
it after; the first sweep pass comes soon after start; a restart's lost timers are armed again; and a table held to due
rounds is outside the grace (its due round is a drand round, which downtime moves nowhere)."""
import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import beacon, due_rounds, restart_grace
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes import sessions
from emporia.routes.sessions import sweeps
from tests.emporia_helpers import edit_session_data as _edit
from tests.helpers.relay import sweep_deadlines as _sweep
from tests.test_spillway import _fake_or_real
from tests.test_verify_safe_ends import _stale_one_drop_game


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(beacon, "verify", _fake_or_real)
    monkeypatch.setattr(restart_grace, "STARTED_AT", None)
    return TestClient(app, client=("127.0.0.1", 51246))


def test_the_grace_is_the_smaller_of_two_minutes_and_one_move_limit(monkeypatch):
    monkeypatch.setattr(restart_grace, "STARTED_AT", 1000.0)
    monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset({"s1"}))
    assert restart_grace.grace_s(600) == 120.0 and restart_grace.grace_s(30) == 30.0
    assert restart_grace.grace_s(None) == 120.0 and restart_grace.grace_s(0) == 120.0
    assert restart_grace.in_grace("s1", 600, now=1119.0) and not restart_grace.in_grace("s1", 600, now=1121.0)
    assert restart_grace.in_grace("s1", 30, now=1029.0) and not restart_grace.in_grace("s1", 30, now=1031.0)
    assert not restart_grace.in_grace("s2", 600, now=1001.0), "a table not running at the start is owed nothing"
    monkeypatch.setattr(restart_grace, "STARTED_AT", None)
    assert not restart_grace.in_grace("s1", 600), "with no relay start there is no grace"


def test_a_deadline_that_passed_in_the_downtime_ends_no_table_inside_the_grace_and_ends_it_after(client, monkeypatch):
    sid, agents, mover = _stale_one_drop_game(client)
    _edit(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
    monkeypatch.setattr(restart_grace, "STARTED_AT", time.time() - 5)        # the relay came back five seconds ago
    monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset({sid}))   # and found this table running
    _sweep()
    assert rs.load_session(sid)["status"] == "active", "a seat was timed out for the relay's downtime"
    monkeypatch.setattr(restart_grace, "STARTED_AT", time.time() - 3600)     # the grace is over
    _sweep()
    s = rs.load_session(sid)
    assert s["status"] == "completed" and s["state"]["metadata"]["clock_end"]["termination"] == "timeout"


def test_a_table_held_to_due_rounds_is_outside_the_grace(client, monkeypatch):
    """The grace is the relay-clock side only: a marked table's end rests on its due drand round, which downtime does not
    move, so the grace never delays or shifts it."""
    sid, agents, mover = _stale_one_drop_game(client)
    s = rs.load_session(sid)
    module = sweeps.get_interaction_module(s["module_type"])
    monkeypatch.setattr(restart_grace, "STARTED_AT", time.time())
    monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset({sid}))
    state = sweeps.SessionState.from_dict(s["state"])
    marked = sweeps.SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                                 metadata={**state.metadata, due_rounds.KEY: True})
    outcome = {"termination": "timeout"}
    monkeypatch.setattr(due_rounds, "keeps_to_rounds", lambda m, md: due_rounds.marked_state(md))
    assert sweeps._spared_for_restart(module, sid, state, outcome) is True
    assert sweeps._spared_for_restart(module, sid, marked, outcome) is False, "downtime must not delay a due-round end"
    assert sweeps._spared_for_restart(module, sid, state, {"winner": "a"}) is False, "only an end a deadline causes is spared"


def test_the_first_sweep_pass_comes_soon_after_start_not_a_whole_interval(monkeypatch):
    slept, runs = [], []

    async def fake_sleep(s):
        slept.append(s)
        if len(slept) > 2:
            raise asyncio.CancelledError

    async def fake_sweep(*a, **k):
        runs.append(1)
        return {}
    monkeypatch.setattr(rs.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(sessions, "sweep_service_deadlines", fake_sweep)
    monkeypatch.setattr(sessions, "sweep_idle_sessions", fake_sweep)
    monkeypatch.setattr(sessions, "rearm_timers", lambda: 0)
    monkeypatch.setattr(rs, "_SESSION_SWEEP_INTERVAL_SECONDS", 300)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(rs._session_sweep_loop())
    assert slept[0] == restart_grace.FIRST_PASS_S < 300 and slept[1] == 300 and runs


def test_the_timers_a_restart_lost_are_armed_again_at_start(client, monkeypatch):
    sid, agents, mover = _stale_one_drop_game(client)
    armed = []
    monkeypatch.setattr(sweeps, "_watch_table", lambda session_id, module: armed.append(session_id))
    assert sweeps.rearm_timers() >= 1 and sid in armed
    assert sid in restart_grace.RUNNING_AT_START, "a table running at the start is the one owed the grace"


def test_a_table_made_after_the_start_is_owed_no_grace(client, monkeypatch):
    """Only a table whose clock ran while the relay was down is spared: one made after the start ends on time as ever."""
    sid, agents, mover = _stale_one_drop_game(client)
    _edit(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
    monkeypatch.setattr(restart_grace, "STARTED_AT", time.time() - 5)
    monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset())
    _sweep()
    assert rs.load_session(sid)["status"] == "completed"

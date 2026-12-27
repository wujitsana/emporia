"""A move is one write: state, step, status, attempt key and action row land together or not at all (step0 2.1.4, G1)."""
from __future__ import annotations

import asyncio

import pytest

from emporia import move_attempt
from emporia import relay_server as rs
from emporia.module_sdk import SessionState
from emporia.routes.sessions import action, sweeps
from tests.test_move_attempt import _attempt_of, _body, _game, _move, _rows


def _stored(sid):
    s = rs.load_session(sid)
    return s["status"], s["step_number"], s["state"]["data"], len(_rows(sid))


def _before_the_last_move(client):
    sid, a, b = _game(client)
    for who, move in ((a, "e2e4"), (b, "e7e5")):
        assert _move(client, sid, _body(client, sid, who, move)).status_code == 200
    return sid, a, b


def test_a_last_move_that_fails_at_its_second_write_leaves_nothing_and_lands_on_the_retry(client, monkeypatch):
    sid, a, _b = _before_the_last_move(client)
    body = _body(client, sid, a, "win", move_attempt.new_key())
    before = _stored(sid)

    def broken(*args, **kw):
        raise RuntimeError("the action row could not be written")
    monkeypatch.setattr(rs, "record_action", broken)
    with pytest.raises(RuntimeError):
        _move(client, sid, body)
    monkeypatch.undo()
    assert _stored(sid) == before and before[0] == "active"
    assert (_attempt_of(sid, a) or {}).get("key") != body["attempt_key"]
    landed = _move(client, sid, body)
    assert landed.status_code == 200 and landed.json()["is_terminal"] is True and "replay" not in landed.json()
    again = _move(client, sid, body).json()
    assert again["replay"] is True and again["is_terminal"] is True and again["outcome"] == landed.json()["outcome"]
    assert rs.load_session(sid)["status"] == "completed" and len(_rows(sid)) == before[3] + 1


def test_an_end_that_lands_first_leaves_no_trace_of_the_late_move(client, monkeypatch):
    sid, a, _b = _before_the_last_move(client)
    body = _body(client, sid, a, "win", move_attempt.new_key())
    before = _stored(sid)
    real, calls = action._require_step_still, []

    def another_end_lands_after_the_check(session_id, step):
        if calls:
            return real(session_id, step)
        calls.append(step)
        assert rs.claim_session_status(session_id, "active", "completed")
    monkeypatch.setattr(action, "_require_step_still", another_end_lands_after_the_check)
    late = _move(client, sid, body)
    assert late.status_code == 400 and late.json()["detail"] == "Session not active: completed", late.text
    assert _stored(sid) == ("completed", *before[1:])
    assert (_attempt_of(sid, a) or {}).get("key") != body["attempt_key"]


def test_of_two_racing_last_moves_exactly_one_wins(client, monkeypatch):
    sid, a, _b = _before_the_last_move(client)
    bodies = [rs.SubmitActionRequest(**_body(client, sid, a, "win", move_attempt.new_key())) for _ in range(2)]
    rows = len(_rows(sid))
    real = action._with_beacon

    async def both_load_before_either_writes(module, session_id, state):
        await asyncio.sleep(0.01)
        return await real(module, session_id, state)
    monkeypatch.setattr(action, "_with_beacon", both_load_before_either_writes)
    check, calls = action._require_step_still, []

    def not_before_either_write(session_id, step):      # the two checks ahead of the write say nothing
        calls.append(step)
        if len(calls) > 2:
            check(session_id, step)
    monkeypatch.setattr(action, "_require_step_still", not_before_either_write)

    async def race():      # past the per-table lock: the write's own condition is what is under test
        return await asyncio.gather(*(action.submit_action.__wrapped__(sid, b) for b in bodies), return_exceptions=True)
    got = asyncio.run(race())
    won = [r for r in got if isinstance(r, dict)]
    assert len(won) == 1 and won[0]["is_terminal"] is True, got
    assert [r.status_code for r in got if not isinstance(r, dict)] == [400], got
    assert len(calls) == 3 and len(_rows(sid)) == rows + 1 and rs.load_session(sid)["status"] == "completed"


def test_a_conditional_save_writes_nothing_when_the_table_moved(client):
    sid, _a, _b = _game(client)
    s = rs.load_session(sid)
    from emporia.module_sdk import SessionState
    wrote = []
    for expect in (("active", s["step_number"] + 1), ("completed", s["step_number"])):
        assert rs.save_session(
            sid, s["module_type"], s["config"], s["payment_rules"], SessionState.from_dict(s["state"]), s["current_agent"],
            s["step_number"] + 1, "completed", s["participants"], s["created_at"], s["updated_at"],
            expect=expect, then=wrote.append) is False
    assert wrote == [] and rs.load_session(sid)["status"] == "active"


def test_a_hold_the_sweep_noted_while_the_move_waited_is_kept(client, monkeypatch):
    sid, a, _b = _game(client)
    body = _body(client, sid, a, "e2e4")
    real = action._with_beacon

    async def the_sweep_notes_a_hold(module, session_id, state):
        sweeps._hold_for_beacon(module, rs.load_session(session_id), state, 1000, 2_000_000_000.0, clocks=False)
        return await real(module, session_id, state)
    monkeypatch.setattr(action, "_with_beacon", the_sweep_notes_a_hold)
    assert _move(client, sid, body).status_code == 200
    assert rs.load_session(sid)["state"]["metadata"][sweeps.HOLD_KEY]["round"] == 1000


def test_a_conditional_save_does_not_bring_back_a_row_that_is_gone(client):
    sid, _a, _b = _game(client)
    s = rs.load_session(sid)
    gone = f"{sid}_gone"
    assert rs.save_session(
        gone, s["module_type"], s["config"], s["payment_rules"], SessionState.from_dict(s["state"]), s["current_agent"],
        s["step_number"] + 1, "active", s["participants"], s["created_at"], s["updated_at"],
        expect=("active", s["step_number"])) is False
    assert rs.load_session(gone) is None

"""A stored move's signed log line and notices are never lost: what is left undone is finished, once."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from emporia import move_attempt, relay_state, session_audit, session_rows
from emporia import relay_server as rs
from emporia.routes.sessions import action, owed, sweeps
from tests.emporia_helpers import edit_session_data
from tests.test_move_attempt import _body, _game, _move


def _lines(sid, signature):
    return [e for e in session_audit.get_public_log(sid) if e.get("signature") == signature]


def _turns(agent):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT payload_json FROM agent_inbox WHERE agent_id = ? AND event_type = 'your_turn'",
                            (agent,)).fetchall()
    return [json.loads(r[0]) for r in rows]


def _cannot(*args, **kwargs):
    raise OSError("the disk is full")


def test_a_line_that_could_not_be_appended_is_appended_by_the_replay(client, monkeypatch):
    sid, a, b = _game(client)
    body = _body(client, sid, a, "e2e4", move_attempt.new_key())
    before = len(_turns(b))
    monkeypatch.setattr(action, "log_public_receipt", _cannot)
    monkeypatch.setattr(session_audit, "log_public_receipt", _cannot)
    refused = _move(client, sid, body)
    assert refused.status_code == 503 and "try again shortly" in refused.json()["detail"], refused.text
    assert rs.load_session(sid)["step_number"] == 1 and not _lines(sid, body["signature"])
    assert _move(client, sid, body).status_code == 503     # still unwritable: a replay is not answered as a success
    monkeypatch.undo()
    again = _move(client, sid, body).json()
    assert again["replay"] is True and again["receipt"]["block_hash"] == _lines(sid, body["signature"])[0]["block_hash"]
    assert len(_lines(sid, body["signature"])) == 1 and not owed.owed_rows(sid)
    assert len(_turns(b)) == before + 1 and session_audit.verify_chain(sid)[0]


def test_a_relay_stopped_after_the_append_finishes_the_notices_without_a_second_line(client, monkeypatch):
    sid, a, b = _game(client)
    body = _body(client, sid, a, "e2e4")
    before = len(_turns(b))
    monkeypatch.setattr(action, "action_receipt", _cannot)
    with pytest.raises(OSError):
        _move(client, sid, body)
    monkeypatch.undo()
    assert len(_lines(sid, body["signature"])) == 1 and owed.owed_rows(sid) and len(_turns(b)) == before
    asyncio.run(owed.finish_all_owed())
    asyncio.run(owed.finish_all_owed())
    assert len(_lines(sid, body["signature"])) == 1 and not owed.owed_rows(sid) and len(_turns(b)) == before + 1


def test_a_move_that_goes_through_owes_nothing(client):
    sid, a, _b = _game(client)
    body = _body(client, sid, a, "e2e4")
    assert _move(client, sid, body).status_code == 200
    assert len(_lines(sid, body["signature"])) == 1 and not owed.owed_rows(sid)


def test_a_line_cut_short_does_not_swallow_the_next(client):
    sid, a, _b = _game(client)
    with (session_audit._PUBLIC_DIR / f"{sid}.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"sender": "cut')
    body = _body(client, sid, a, "e2e4")
    assert _move(client, sid, body).status_code == 200 and len(_lines(sid, body["signature"])) == 1


def test_no_clock_ends_a_table_that_is_owed_a_line_and_the_seat_gets_its_time_back(client, monkeypatch):
    sid, a, b = _game(client)
    body = _body(client, sid, a, "e2e4")
    monkeypatch.setattr(action, "log_public_receipt", _cannot)
    assert _move(client, sid, body).status_code == 503
    monkeypatch.undo()
    long_ago = (datetime.now(UTC) - timedelta(hours=30)).isoformat()
    edit_session_data(sid, lambda d: d.__setitem__("turn_started_at", long_ago))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (long_ago, sid))
    s = rs.load_session(sid)
    module = sweeps.get_interaction_module(s["module_type"])
    assert asyncio.run(sweeps._end_on_time(module, s)) == sweeps.GOES_ON
    asyncio.run(sweeps.sweep_idle_sessions())
    assert rs.load_session(sid)["status"] == "active"
    asyncio.run(owed.finish_all_owed())
    started = rs.load_session(sid)["state"]["data"]["turn_started_at"]
    assert datetime.now(UTC) - datetime.fromisoformat(started) < timedelta(minutes=1)


def test_a_game_already_announced_is_not_announced_again(client, monkeypatch):
    sid, a, b = _game(client)
    for who, move in ((a, "e2e4"), (b, "e7e5")):
        assert _move(client, sid, _body(client, sid, who, move)).status_code == 200
    body = _body(client, sid, a, "win")

    monkeypatch.setattr(action, "paid_up", _cannot)      # the relay stops after the notices, before the row is dropped
    with pytest.raises(OSError):
        _move(client, sid, body)
    monkeypatch.undo()

    def ends():
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute("SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND event_type = 'session_completed' "
                                "AND instr(payload_json, ?) > 0", (b, sid)).fetchone()[0]
    assert rs.load_session(sid)["status"] == "completed" and ends() == 1 and owed.owed_rows(sid)
    asyncio.run(owed.finish_all_owed())
    assert ends() == 1 and not owed.owed_rows(sid)


def test_a_row_that_cannot_be_read_is_set_aside_and_holds_nothing_up(client, monkeypatch):
    bad_sid, c, _d = _game(client)
    sid, a, _b = _game(client)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for name, value in ((f"{bad_sid}:00000000", "{not json"), (f"{bad_sid}:00000001", '{"line": {}, "post_say": 1}')):
            conn.execute("INSERT INTO relay_secrets (name, value) VALUES (?, ?)", (owed.PREFIX + name, value))
    body = _body(client, sid, a, "e2e4")
    monkeypatch.setattr(action, "action_receipt", _cannot)
    with pytest.raises(OSError):
        _move(client, sid, body)
    monkeypatch.undo()
    asyncio.run(owed.finish_all_owed())
    assert not owed.owed_rows() and len(_lines(sid, body["signature"])) == 1
    assert _move(client, bad_sid, _body(client, bad_sid, c, "e2e4")).status_code == 200


def test_a_deleted_session_takes_its_owed_rows_with_it(client, monkeypatch):
    sid, a, _b = _game(client)
    monkeypatch.setattr(action, "log_public_receipt", _cannot)
    assert _move(client, sid, _body(client, sid, a, "e2e4")).status_code == 503
    monkeypatch.undo()
    assert owed.owed_rows(sid)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        session_rows.delete_session_rows(conn, sid)
    assert not owed.owed_rows(sid)

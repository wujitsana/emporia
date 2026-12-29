"""A game's end is owed to its seats from the write that ends it: a relay that stops still tells each of them, once."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from emporia import beacon, relay_state
from emporia import relay_server as rs
from emporia.routes.sessions import action, finish, owed, sweeps
from tests.emporia_helpers import edit_session_data
from tests.test_move_attempt import _body, _game, _move
from tests.test_move_sweep_race import _stale_one_drop_game
from tests.test_spillway import _fake_or_real


def _told(agent, sid, kind):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND event_type = ? "
                            "AND instr(payload_json, ?) > 0", (agent, kind, sid)).fetchone()[0]


def _settlements(sid):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM settlements WHERE session_id = ?", (sid,)).fetchone()[0]


def _stop(*args, **kwargs):
    raise RuntimeError("stopped")


def _finish_twice():
    asyncio.run(owed.finish_all_owed())
    asyncio.run(owed.finish_all_owed())


@pytest.fixture
def timed(client, monkeypatch):
    """A running table whose move clock ran out: `(sid, a, b, module, row)`."""
    monkeypatch.setattr(beacon, "verify", _fake_or_real)

    def make():
        sid, agents, _ = _stale_one_drop_game(client)
        edit_session_data(sid, lambda d: d.__setitem__("turn_started_at", (datetime.now(UTC) - timedelta(seconds=700)).isoformat()))
        s = rs.load_session(sid)
        return sid, *agents, sweeps.get_interaction_module(s["module_type"]), s
    return make


def test_a_game_the_clock_ended_is_told_after_a_stop(timed, monkeypatch):
    sid, a, b, module, s = timed()
    with monkeypatch.context() as broken:
        broken.setattr(sweeps, "_finish_session", _stop)       # killed between the end and the news of it
        with pytest.raises(RuntimeError):
            asyncio.run(sweeps._end_on_time(module, s))
    assert rs.load_session(sid)["status"] == "completed" and not _told(a, sid, "session_completed")
    _finish_twice()
    assert [_told(p, sid, "session_completed") for p in (a, b)] == [1, 1]
    assert _settlements(sid) == 1 and not owed.ends_owed()


def test_an_error_while_the_end_is_told_leaves_it_owed(timed, monkeypatch):
    sid, a, b, module, s = timed()
    with monkeypatch.context() as broken:
        broken.setattr(finish, "_tell_players", _stop)
        with pytest.raises(RuntimeError):
            asyncio.run(sweeps._end_on_time(module, s))
    _finish_twice()
    assert [_told(p, sid, "session_completed") for p in (a, b)] == [1, 1] and _settlements(sid) == 1


def test_only_the_seat_that_was_not_told_is_told(timed, monkeypatch):
    sid, a, b, module, s = timed()

    async def one_seat(session, event):
        await rs.broadcast_to_agent(session["participants"][0], event)
        raise RuntimeError("stopped")
    with monkeypatch.context() as broken:
        broken.setattr(finish, "_tell_players", one_seat)
        with pytest.raises(RuntimeError):
            asyncio.run(sweeps._end_on_time(module, s))
    _finish_twice()
    assert [_told(p, sid, "session_completed") for p in (a, b)] == [1, 1]


def test_an_abandoned_game_is_told_after_a_stop(client, monkeypatch):
    sid, a, b = _game(client)
    with monkeypatch.context() as broken:
        broken.setattr(rs, "broadcast_to_session", _stop)
        with pytest.raises(RuntimeError):
            asyncio.run(finish._abandon(rs.load_session(sid), reason="no action for 24h"))
    assert rs.load_session(sid)["status"] == "abandoned" and not _told(a, sid, "session_abandoned")
    _finish_twice()
    assert [_told(p, sid, "session_abandoned") for p in (a, b)] == [1, 1] and not owed.ends_owed()


def test_a_game_a_move_ended_is_told_after_a_stop(client, monkeypatch):
    sid, a, b = _game(client)
    for who, move in ((a, "e2e4"), (b, "e7e5")):
        assert _move(client, sid, _body(client, sid, who, move)).status_code == 200
    body = _body(client, sid, a, "win")
    with monkeypatch.context() as broken:
        broken.setattr(action, "_finish_session", _stop)
        with pytest.raises(RuntimeError):
            _move(client, sid, body)
    _finish_twice()
    assert [_told(p, sid, "session_completed") for p in (a, b)] == [1, 1] and not owed.ends_owed()


def test_ends_that_go_through_owe_nothing_and_tell_once(client, timed):
    sid, a, b, module, s = timed()
    assert asyncio.run(sweeps._end_on_time(module, s)) == sweeps.ENDED
    other, c, d = _game(client)
    asyncio.run(finish._abandon(rs.load_session(other), reason="x"))
    assert not owed.ends_owed()
    _finish_twice()
    assert [_told(p, sid, "session_completed") for p in (a, b)] == [1, 1]
    assert [_told(p, other, "session_abandoned") for p in (c, d)] == [1, 1]


def test_a_game_ended_before_the_note_existed_is_not_told_again(client):
    sid, a, b = _game(client)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # as an earlier version left it: ended, nothing noted
        conn.execute("UPDATE sessions SET status = 'completed' WHERE session_id = ?", (sid,))
    _finish_twice()
    assert not _told(a, sid, "session_completed") and not _told(b, sid, "session_completed")


def _put_note(sid, value):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO relay_secrets (name, value) VALUES (?, ?)", (f"owed_end:{sid}:end", value))


@pytest.mark.parametrize("damaged", ["{not json", "[1]"])
def test_a_note_that_cannot_be_read_is_set_aside_and_the_others_are_done(client, monkeypatch, damaged):
    """Review E-1: one unreadable note stopped all owed work."""
    sid, a, b = _game(client)
    with monkeypatch.context() as broken:
        broken.setattr(rs, "broadcast_to_session", _stop)
        with pytest.raises(RuntimeError):
            asyncio.run(finish._abandon(rs.load_session(sid), reason="x"))
    other, _, _ = _game(client)
    _put_note(other, damaged)
    _finish_twice()
    assert [_told(p, sid, "session_abandoned") for p in (a, b)] == [1, 1] and not owed.ends_owed()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        kept = conn.execute("SELECT value FROM relay_secrets WHERE name = ?", (f"owed_bad:{other}:end",)).fetchone()
    assert kept[0] == damaged


@pytest.mark.parametrize("by_clock", [True, False])
def test_a_note_with_no_outcome_tells_the_stored_result(client, timed, monkeypatch, by_clock):
    """Review E-2: the seats were told `outcome {}`."""
    if by_clock:
        sid, a, b, module, s = timed()
        with monkeypatch.context() as broken:
            broken.setattr(sweeps, "_finish_session", _stop)
            with pytest.raises(RuntimeError):
                asyncio.run(sweeps._end_on_time(module, s))
    else:
        sid, a, b = _game(client)
        for who, move in ((a, "e2e4"), (b, "e7e5")):
            assert _move(client, sid, _body(client, sid, who, move)).status_code == 200
        with monkeypatch.context() as broken:
            broken.setattr(action, "_finish_session", _stop)
            with pytest.raises(RuntimeError):
                _move(client, sid, _body(client, sid, a, "win"))
    outcome = owed.ends_owed()[sid]["outcome"]
    _put_note(sid, "{}")
    _finish_twice()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT payload_json FROM agent_inbox WHERE agent_id = ? AND event_type = 'session_completed' "
                           "AND instr(payload_json, ?) > 0", (b, sid)).fetchone()
    assert outcome and json.loads(row[0])["outcome"] == outcome


@pytest.mark.parametrize("status", ["waiting", "active"])
def test_who_abandoned_is_kept_across_a_stop(client, monkeypatch, status):
    """Review E-3: after a stop `abandoned_by` and `abandoned_before_start` were never written, and standing could
    blame the seat whose turn it was."""
    def end(stop):
        sid, a, b = _game(client)
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE sessions SET status = ? WHERE session_id = ?", (status, sid))
        with monkeypatch.context() as broken:
            if stop:
                broken.setattr(finish, "_turn_done", _stop)      # killed right after the write that ended it
                with pytest.raises(RuntimeError):
                    asyncio.run(finish._abandon(rs.load_session(sid), reason=f"abandoned by {b}", by=b))
            else:
                asyncio.run(finish._abandon(rs.load_session(sid), reason=f"abandoned by {b}", by=b))
        _finish_twice()
        meta = rs.load_session(sid)["state"].get("metadata") or {}
        assert meta.get("abandoned_by") == b
        return meta.get("abandoned_before_start")

    assert end(stop=True) == end(stop=False) == (True if status == "waiting" else None)


def test_the_clock_end_and_its_note_are_one_write(timed, monkeypatch):
    """Review E-5: the claim opened a second connection while the first was open."""
    sid, a, b, module, s = timed()
    opened, real = [], relay_state.get_db
    monkeypatch.setattr(relay_state, "get_db", lambda: opened.append(1) or real())
    state = finish.SessionState.from_dict(s["state"])
    assert finish._store_clock_end(sid, state, {"outcome_type": "won"}, loaded=state.metadata, claim=True)
    assert len(opened) == 1 and sid in owed.ends_owed()


def test_a_last_move_the_clock_ends_is_stored_with_its_end(client, monkeypatch):
    """The move and the clock's end it made were two writes: a relay stopped in between kept the move without the end."""
    sid, a, b = _game(client)
    for who, move in ((a, "e2e4"), (b, "e7e5")):
        assert _move(client, sid, _body(client, sid, who, move)).status_code == 200

    async def stamped(module, s, state, outcome, now_ts):
        return state, True, outcome
    body = _body(client, sid, a, "win")
    with monkeypatch.context() as broken:
        broken.setattr(action, "_is_move_clock_end", lambda *x: True)
        broken.setattr(action, "_stamp_due", stamped)
        broken.setattr(action, "log_public_receipt", _stop)        # killed right after the move's write
        with pytest.raises(RuntimeError):
            _move(client, sid, body)
    row = rs.load_session(sid)
    assert row["status"] == "completed" and row["state"]["metadata"]["clock_end"]
    _finish_twice()
    assert [_told(p, sid, "session_completed") for p in (a, b)] == [1, 1] and not owed.ends_owed()

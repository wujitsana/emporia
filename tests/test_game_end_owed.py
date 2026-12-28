"""A game's end is owed to its seats from the write that ends it: a relay that stops still tells each of them, once."""
from __future__ import annotations

import asyncio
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

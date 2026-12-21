"""The relay and console review of 12-20, second file: the fixes the relay builder made (the first three are in
tests/test_review_1220_relay.py).

Review of C-L6 / R-M2: the console compared a cookie, a page secret and a link key from the browser with
`compare_digest` on `str`, which raises on text that is not ASCII: a 500 where the answer is "no".
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from emporia.console import app as console_app


def _token_console():
    from tests.test_console import _console
    return _console(session_token="k" * 8 + "-link")


def test_a_secret_that_is_not_ascii_is_a_wrong_secret_not_an_error():
    c = _token_console()
    assert console_app._authorized(c, {c.cookie_name: "\u00e9"}, "127.0.0.1:8090") is False
    assert console_app._authorized(c, {c.cookie_name: c.cookie_secret}, "127.0.0.1:8090", "\u00e9") is False
    assert console_app._authorized(c, {c.cookie_name: c.cookie_secret}, "127.0.0.1:8090", c.page_secret) is True


def test_a_link_key_that_is_not_ascii_answers_as_a_wrong_key():
    c = _token_console()
    web = TestClient(console_app.build_app(c), raise_server_exceptions=False, follow_redirects=False)
    r = web.get("/session", params={"key": "\u00e9\u00e9"})
    assert r.status_code < 500, r.status_code
    assert c.link_key is not None, "a wrong key does not use the link up"


# R-M3: a player could turn a finished public game private by linking a members-only room to it after the end: the game
# left the standings, the export and its replay page. A room now narrows a game only when linked before the end (rows
# from before), and the route takes a narrowing link only from the creator before anyone else sat down.

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from emporia import relay_server as rs
from emporia import relay_state
from tests.emporia_helpers import _publish_enc_key, _register_keyed, _signed_room
from tests.helpers.http import agent_header as _hdr


@pytest.fixture
def relay():
    return TestClient(rs.app, client=("127.0.0.1", 51220))


def _public_game(relay, *, joined: bool = True) -> tuple[str, str, str]:
    a, b = f"m3a_{uuid.uuid4().hex[:6]}", f"m3b_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register_keyed(relay, x)
        assert _publish_enc_key(relay, x).status_code == 200
    sid = relay.post("/sessions", json={"module_type": "emporia:blotto:v2", "creator_agent_id": a, "config": {}},
                     headers=_hdr(a)).json()["session_id"]
    if joined:
        assert relay.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b)).status_code == 200
    return sid, a, b


def _end(sid: str, loser: str) -> None:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET status = 'abandoned', current_agent = ?, step_number = 1, updated_at = ? "
                     "WHERE session_id = ?", (loser, datetime.now(UTC).isoformat(), sid))


def _sealed_room(relay, who: str, sid: str):
    return relay.post("/rooms", json=_signed_room(who, {"name": "side room", "room_type": "private", "gate_type": "invite",
                                                        "encrypted": True, "linked_session_id": sid}), headers=_hdr(who))


def _row_linked(sid: str, who: str, at: str) -> None:
    """A room row as a relay before this rule stored it (the route now refuses the late ones)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO rooms (room_id, name, room_type, gate_type, creator_id, linked_session_id, created_at, "
                     "updated_at) VALUES (?, 'side room', 'private', 'invite', ?, ?, ?, ?)",
                     (f"room_{uuid.uuid4().hex[:10]}", who, sid, at, at))


def _visibility(sid: str) -> str:
    return rs._session_visibility(rs.load_session(sid))


def _public_record(sid: str) -> bool:
    from emporia import public_records
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return public_records.public_game(conn, sid) is not None


def test_a_finished_public_game_cannot_be_linked_private(relay):
    sid, a, b = _public_game(relay)
    _end(sid, b)
    for who in (b, a):
        r = _sealed_room(relay, who, sid)
        assert r.status_code == 403 and "that game is public" in r.json()["detail"], (who, r.status_code, r.text)
    assert _visibility(sid) == "public"
    assert relay.get(f"/sessions/{sid}").status_code == 200, "anyone still reads the finished game"


def test_a_room_linked_after_the_end_on_an_older_relay_hides_nothing(relay):
    sid, a, b = _public_game(relay)
    _end(sid, b)
    assert _public_record(sid)
    _row_linked(sid, b, (datetime.now(UTC) + timedelta(seconds=5)).isoformat())
    assert _visibility(sid) == "public", "the loser's late room leaves the record where it was"
    assert _public_record(sid), "and it is still a public record (the export, the replay, a mark)"


def test_a_room_linked_while_the_game_ran_still_keeps_it_private(relay):
    """Rows from before the rule: what the players sent after such a link was sent to a private game, and stays so."""
    sid, a, b = _public_game(relay)
    _row_linked(sid, b, datetime.now(UTC).isoformat())
    assert _visibility(sid) == "participants"
    _end(sid, b)
    assert _visibility(sid) == "participants"
    assert relay.get(f"/sessions/{sid}").status_code == 404


def test_a_running_public_game_is_not_turned_private_once_a_second_player_sits(relay):
    sid, a, b = _public_game(relay)
    for who in (b, a):
        r = _sealed_room(relay, who, sid)
        assert r.status_code == 403 and "before anyone else joins" in r.json()["detail"], (who, r.status_code, r.text)
    assert _visibility(sid) == "public"
    plain = relay.post("/rooms", json=_signed_room(b, {"name": "open table talk", "room_type": "public",
                                                       "linked_session_id": sid}), headers=_hdr(b))
    assert plain.status_code == 200, "a public open room narrows nothing and is still taken"


def test_its_creator_still_makes_a_game_private_before_anyone_joins(relay):
    sid, a, b = _public_game(relay, joined=False)
    assert _sealed_room(relay, a, sid).status_code == 200
    assert _visibility(sid) == "participants"
    assert relay.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b)).status_code == 200
    assert _visibility(sid) == "participants"

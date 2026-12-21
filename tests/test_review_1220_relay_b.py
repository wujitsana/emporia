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


# R-M4 / R-L6: the public cache held up to 512 answers of any size under keys of raw query text, expired answers left
# only when it was full, and a burst for one answer computed it once per request.

import asyncio


@pytest.fixture
def cache(monkeypatch):
    from emporia.routes import standing as ST
    monkeypatch.setenv("EMPORIA_PUBLIC_CACHE_SECONDS", "30")
    monkeypatch.setattr(ST, "_PUBLIC_CACHE", {})
    monkeypatch.setattr(ST, "_PUBLIC_INFLIGHT", {})
    return ST


def test_the_public_cache_is_bounded_by_what_it_holds(cache, monkeypatch):
    monkeypatch.setattr(cache, "_PUBLIC_VALUE_MAX_BYTES", 10_000)
    monkeypatch.setattr(cache, "_PUBLIC_CACHE_MAX_BYTES", 30_000)

    async def fill():
        for i in range(40):
            await cache.cached_public(("page", i), lambda: "x" * 4_000)
        await cache.cached_public(("large",), lambda: ["y" * 6_000, "z" * 6_000])
        await cache.cached_public(("long key", "k" * 2_000), lambda: "small")
    asyncio.run(fill())
    kept = cache._PUBLIC_CACHE
    assert ("large",) not in kept, "an answer above the ceiling is served and not kept"
    assert not any(k[0] == "long key" for k in kept), "nor one under a key as long as a caller likes"
    assert ("page", 39) in kept and ("page", 0) not in kept, "the oldest answers leave first"
    assert sum(hit[2] for hit in kept.values()) <= 30_000 and len(kept) < 40


def test_expired_answers_leave_on_the_next_insert(cache, monkeypatch):
    clock = [1000.0]
    import time
    import types
    monkeypatch.setattr(cache, "time", types.SimpleNamespace(monotonic=lambda: clock[0], time=time.time))  # its clock only

    async def run():
        for i in range(5):
            await cache.cached_public(("old", i), lambda: "v")
        clock[0] += 31
        await cache.cached_public(("new",), lambda: "v")
    asyncio.run(run())
    assert list(cache._PUBLIC_CACHE) == [("new",)]


def test_a_burst_for_one_answer_computes_it_once(cache):
    import threading
    calls, gate = [], threading.Event()

    def slow():
        calls.append(1)
        gate.wait(5)
        return {"n": len(calls)}

    async def burst():
        tasks = [asyncio.create_task(cache.cached_public(("burst",), slow)) for _ in range(8)]
        await asyncio.sleep(0.05)
        gate.set()
        return await asyncio.gather(*tasks)
    answers = asyncio.run(burst())
    assert len(calls) == 1 and all(a == {"n": 1} for a in answers), (len(calls), answers)
    assert not cache._PUBLIC_INFLIGHT


def test_a_failed_computation_is_each_callers_own_and_is_not_kept(cache):
    calls = []

    def fails():
        calls.append(1)
        raise ValueError("no")

    async def burst():
        return await asyncio.gather(*(cache.cached_public(("bad",), fails) for _ in range(3)), return_exceptions=True)
    got = asyncio.run(burst())
    assert all(isinstance(g, ValueError) for g in got) and ("bad",) not in cache._PUBLIC_CACHE
    assert not cache._PUBLIC_INFLIGHT


def test_the_export_checks_its_parameters_before_they_are_a_cache_key(relay, cache):
    assert relay.get("/games/export", params={"since": "not-a-time-" + uuid.uuid4().hex}).status_code == 400
    assert relay.get("/games/export", params={"since": "9" * 41}).status_code == 400
    r = relay.get("/games/export", params={"module": "emporia:no-such-game-" + uuid.uuid4().hex, "since": "2026-01-01"})
    assert r.status_code == 200 and r.text == "" and r.headers["x-next-since"] == "2026-01-01"
    assert not any(k[0] == "games_export" for k in cache._PUBLIC_CACHE), "nothing was read or kept for a game not offered"
    for since in ("2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00.123456 00:00", "2026-01-01T00:00:00Z", ""):
        assert relay.get("/games/export", params={"since": since, "limit": 2}).status_code == 200, since

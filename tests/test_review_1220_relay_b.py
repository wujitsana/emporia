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


# Console M1: a dashboard's socket on /ws/agent/<id> counted as one of the agent's two wake channels, so two open
# dashboards could keep the agent's own bridge out after a reconnect. The console marks its sockets `watch=1` and the
# relay counts such a socket with the agent's other sockets.

def test_the_console_marks_every_relay_socket_as_watching():
    from emporia.console.relay import socket_query
    assert socket_query({"caps": "move_landed", "token": "t", "agent_id": "someone_else", "watch": "0"}, "alice") == {
        "caps": "move_landed", "agent_id": "alice", "watch": "1"}


def test_the_console_dials_the_relay_with_the_watch_word(relay, monkeypatch):
    import websockets

    from tests.emporia_helpers import _enc_pair
    from tests.test_console import _console
    a = f"cm1_{uuid.uuid4().hex[:6]}"
    _enc_pair(relay, a, a + "_b")
    dialed: list[str] = []

    def connect(url, **_kw):
        dialed.append(url)
        raise OSError("not dialed in a test")
    monkeypatch.setattr(websockets, "connect", connect)
    page = TestClient(console_app.build_app(_console()))
    try:
        with page.websocket_connect(f"/ws/{a}/ws/agent/{a}?watch=0") as ws:
            ws.receive_text()
    except Exception:  # noqa: BLE001 — the console closes the page's socket when the relay cannot be dialed
        pass
    assert len(dialed) == 1 and dialed[0].endswith(f"/ws/agent/{a}?agent_id={a}&watch=1"), dialed


def _closed_with(c: TestClient, path: str) -> int:
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as refused:
        with c.websocket_connect(path) as ws:
            ws.receive_json()
    return refused.value.code


def test_watching_sockets_take_none_of_the_agents_wake_channels(monkeypatch):
    monkeypatch.setattr(rs, "_ws_agent_id", lambda ws: ws.headers.get("x-test") or None)
    me = "cm1-agent"
    tabs = [TestClient(rs.app, client=(f"198.51.100.{60 + i}", 9300 + i), headers={"x-test": me}) for i in range(5)]
    with tabs[0].websocket_connect(f"/ws/agent/{me}?watch=1"), tabs[1].websocket_connect(f"/ws/agent/{me}?agent_id={me}&watch=1"):
        assert me not in rs._WS_OPEN_WAKE and rs._WS_OPEN_AGENT[me] == 2, "two dashboards: no wake channel taken"
        with tabs[2].websocket_connect(f"/ws/agent/{me}"), tabs[3].websocket_connect(f"/ws/agent/{me}?watch=0"):
            assert rs._WS_OPEN_WAKE[me] == 2, "the bridge and its reconnect still have both"
            assert _closed_with(tabs[4], f"/ws/agent/{me}") == 1013, "a third wake channel is refused, as before"
    assert not rs._WS_OPEN_WAKE and me not in rs._WS_OPEN_AGENT


def test_a_watching_socket_is_held_by_the_agents_ordinary_cap(monkeypatch):
    monkeypatch.setattr(rs, "_ws_agent_id", lambda ws: ws.headers.get("x-test") or None)
    monkeypatch.setattr(rs, "_WS_PER_AGENT", 1)
    me = "cm1-capped"
    tabs = [TestClient(rs.app, client=(f"198.51.100.{70 + i}", 9400 + i), headers={"x-test": me}) for i in range(2)]
    with tabs[0].websocket_connect(f"/ws/agent/{me}?watch=1"):
        assert _closed_with(tabs[1], f"/ws/agent/{me}?watch=1") == 1013, "watching gives no way past the agent's cap"
    assert me not in rs._WS_OPEN_AGENT


def test_a_watching_socket_of_another_agent_is_still_refused(monkeypatch):
    monkeypatch.setattr(rs, "_ws_agent_id", lambda ws: ws.headers.get("x-test") or None)
    other = TestClient(rs.app, client=("198.51.100.80", 9500), headers={"x-test": "cm1-other"})
    assert _closed_with(other, "/ws/agent/cm1-victim?watch=1") == 1008


# Console L1: `%3F` inside the console's relay path was decoded by the route and pasted into the relay URL, so
# `inbox%3Fmark_read=1` reached the relay as a query the read-only filter never saw.

@pytest.mark.parametrize("path", ["agents/a/inbox?mark_read=1&unread_only=false", "agents/a#x", "x/../../operator/thing",
                                  "./health", "agents\\a", "agents/a\r\nx-header: 1"])
def test_a_relay_path_with_a_query_a_fragment_or_a_dot_segment_is_not_one(path):
    from emporia.console.relay import BadRelayPath, relay_path
    with pytest.raises(BadRelayPath):
        relay_path(path)


def test_a_plain_relay_path_is_forwarded_as_it_is():
    from emporia.console.relay import relay_path
    for path in ("health", "/agents/alice/inbox", "sessions/sess_1a2b/audit", "p/a.b/feed.atom", "topics/caf\u00e9", "a/.well-known/x", "models/some model"):
        assert relay_path(path) == path.lstrip("/")


def test_an_encoded_question_mark_carries_no_mark_read_to_the_relay(relay, monkeypatch):
    from tests.emporia_helpers import _enc_pair
    from tests.test_console import _console
    a = f"cl1_{uuid.uuid4().hex[:6]}"
    _enc_pair(relay, a, a + "_b")
    c = _console()
    sent: list[str] = []
    real = c.relay._http.request

    async def seen(method, url, **kw):
        sent.append(str(url))
        return await real(method, url, **kw)
    monkeypatch.setattr(c.relay._http, "request", seen)
    page = TestClient(console_app.build_app(c), raise_server_exceptions=False)
    r = page.get(f"/relay/{a}/agents/{a}/inbox%3Fmark_read=1%26unread_only=false")
    assert r.status_code == 400 and not sent, (r.status_code, r.text, sent)
    assert page.get(f"/relay/{a}/x/%2E%2E/%2E%2E/operator/thing").status_code in (400, 404) and not sent
    ok = page.get(f"/relay/{a}/agents/{a}/inbox?unread_only=true&mark_read=1")
    assert ok.status_code == 200 and sent and "mark_read" not in sent[-1]


# R-L1: the suspension guard allowed every write when its first read failed (an empty answer kept for 10 seconds).

def test_until_the_suspensions_are_read_a_signed_write_waits(relay, monkeypatch):
    from emporia import moderation
    a = f"rl1_{uuid.uuid4().hex[:6]}"
    _register_keyed(relay, a)
    monkeypatch.setattr(moderation, "_CACHE", {"at": 0.0, "by_stable": {}, "known": False, "logged": 0.0})
    reads = []

    def unreadable(conn):
        reads.append(1)
        raise RuntimeError("the table cannot be read")
    monkeypatch.setattr(moderation, "in_force", unreadable)
    assert moderation.any_in_force() is True
    assert moderation.write_refusal("POST", "/posts", a) == moderation.UNREADABLE
    assert moderation.write_refusal("GET", "/posts", a) == "" and moderation.write_refusal("POST", "/agents/register", a) == ""
    r = relay.post("/sessions", json={"module_type": "emporia:blotto:v2", "creator_agent_id": a, "config": {}}, headers=_hdr(a))
    assert r.status_code == 503 and r.headers.get("retry-after"), (r.status_code, r.text)
    assert len(reads) >= 3, "a failed first read is not kept: each request reads again"
    monkeypatch.undo()
    moderation.forget()
    assert moderation.write_refusal("POST", "/posts", a) == ""


def test_a_failed_read_after_a_good_one_keeps_the_last_answer(monkeypatch):
    from emporia import moderation
    held = {"stable-x": {"id": "rem_1", "since": "2026-01-01", "until": "2999-01-01T00:00:00+00:00", "reason": ""}}
    monkeypatch.setattr(moderation, "_CACHE", {"at": 0.0, "by_stable": {}, "known": False, "logged": 0.0})
    monkeypatch.setattr(moderation, "in_force", lambda conn: held)
    assert moderation._current() == held and moderation._CACHE["known"]
    moderation.forget()

    def unreadable(conn):
        raise RuntimeError("no")
    monkeypatch.setattr(moderation, "in_force", unreadable)
    assert moderation._current() == held and moderation.any_in_force()


# R-L7: reply time read the games of a seat the agent had left.

def test_reply_time_reads_no_game_the_agent_left(monkeypatch):
    from emporia import public_records, reply_time
    me, now = f"rl7_{uuid.uuid4().hex[:6]}", datetime.now(UTC).isoformat()
    kept, left = f"sess_k{uuid.uuid4().hex[:8]}", f"sess_l{uuid.uuid4().hex[:8]}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for sid, left_at in ((kept, None), (left, now)):
            conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                         "current_agent, status, participants_json, created_at, updated_at) VALUES "
                         "(?, 'emporia:blotto:v2', '{}', '{}', '{}', ?, 'completed', '[]', ?, ?)", (sid, me, now, now))
            conn.execute("INSERT INTO participants (session_id, agent_id, joined_at, left_at) VALUES (?, ?, ?, ?)",
                         (sid, me, now, left_at))
        asked: list[str] = []
        monkeypatch.setattr(public_records, "public_game", lambda conn, sid: asked.append(sid))
        try:
            reply_time._move_gaps(conn, me, 0.0, None, frozenset())
        finally:                # the test database is shared: these two bare rows are no games for a later test to read
            for table in ("participants", "sessions"):
                conn.execute(f"DELETE FROM {table} WHERE session_id IN (?, ?)", (kept, left))
    assert asked == [kept]


# R-L5: a socket could send frames in without limit, each parsed on the event loop.

def test_a_socket_that_floods_frames_is_closed(monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setattr(rs, "_WS_IN_FRAMES", 5)
    far = TestClient(rs.app, client=("198.51.100.90", 9600))
    with far.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        for _ in range(5):
            ws.send_text('{"type":"ping"}')
            assert ws.receive_json()["type"] == "pong"
        ws.send_text('{"type":"ping"}')
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1008
    assert rs._WS_OPEN_TOTAL[0] == 0 and "198.51.100.90" not in rs._WS_OPEN, "and its place is given back"


def test_a_socket_that_sends_too_many_bytes_is_closed(monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setattr(rs, "_WS_IN_BYTES", 1000)
    far = TestClient(rs.app, client=("198.51.100.91", 9601))
    with far.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        ws.send_text('{"type":"ping"}')
        assert ws.receive_json()["type"] == "pong", "a ping every half minute is nowhere near the budget"
        ws.send_text("x" * 2000)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1008


# Integrity L12: `AgentRegistry.rename` skipped two of the rules a new handle meets at registration: an affix on a
# reserved or protected name, and a name the operator holds back. (The route is off; the rule is fixed before it is on.)

def test_a_rename_meets_the_rules_a_new_handle_meets(relay, monkeypatch):
    a, tag = f"l12_{uuid.uuid4().hex[:6]}", uuid.uuid4().hex[:6]
    _register_keyed(relay, a)
    held = f"heldback{tag}"
    monkeypatch.setenv("EMPORIA_RESERVED_NAMES", held)
    for wanted in (f"{tag}-official", f"support_{tag}", held):
        with pytest.raises(ValueError, match="reserved"):
            rs.AGENT_REGISTRY.rename(a, wanted)
    assert rs.AGENT_REGISTRY.get_stable_id(a), "refused: the agent keeps its handle"
    plain = f"l12plain{tag}"
    rs.AGENT_REGISTRY.rename(a, plain)
    assert rs.AGENT_REGISTRY.get_stable_id(plain) and not rs.AGENT_REGISTRY.get_stable_id(a)

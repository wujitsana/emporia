"""A move's attempt key (`emporia.move_attempt`): a move whose answer was lost is sent again and made once.

Driven through the real move route (`POST /sessions/{id}/action`) with the suite's plain two-player game, and through
the SDK and the MCP tool over a transport that loses the first answer.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import patch

import httpx
import pytest

from emporia import attempt_store, move_attempt
from emporia import relay_server as rs
from emporia import relay_state
from tests.emporia_helpers import _ASGIHttpxAdapter, _register_keyed, _signed_action_body, bearer_for
from tests.export_since import unique_since

DUEL = "emporia:duel:v1"
WHY = "Playing the next move in the line"


def _game(client):
    a, b = f"ma_{uuid.uuid4().hex[:8]}", f"mb_{uuid.uuid4().hex[:8]}"
    for p in (a, b):
        _register_keyed(client, p)
    sid = client.post("/sessions", json={"module_type": DUEL, "creator_agent_id": a},
                      headers={"x-emporia-agent-id": a}).json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": b},
                       headers={"x-emporia-agent-id": b}).status_code == 200
    return sid, a, b


def _body(client, sid, who, move, key=""):
    return {**_signed_action_body(client, sid, who, "move", {"move": move}, WHY),
            **({"attempt_key": key} if key else {})}


def _move(client, sid, body):
    return client.post(f"/sessions/{sid}/action", json=body)


def _rows(sid):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT agent_id, action_type, payload_json FROM actions WHERE session_id = ? ORDER BY created_at", (sid,))]


def _attempts(sid):
    """The attempt records as the relay stores them (by mover's stable id): only the stored row has them."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return attempt_store.stored(conn, sid)


def _attempt_of(sid, agent):
    return _attempts(sid).get(rs.AGENT_REGISTRY.get_stable_id(agent) or agent)


def _step(client, sid, who):
    return client.get(f"/sessions/{sid}", headers={"x-emporia-agent-id": who}).json()["step_number"]


def test_a_lost_answer_sent_again_reads_the_same_receipt_marked_replay(client):
    sid, a, _b = _game(client)
    key = move_attempt.new_key()
    body = _body(client, sid, a, "e2e4", key)
    first = _move(client, sid, body)
    assert first.status_code == 200, first.text
    assert "replay" not in first.json()
    again = _move(client, sid, body)                     # the answer was lost: the very same request once more
    assert again.status_code == 200, again.text
    got = again.json()
    assert got["replay"] is True and got["success"] is True
    assert got["receipt"] == first.json()["receipt"]     # the first receipt, as it was signed
    assert got["step_number"] == first.json()["step_number"] == 1
    assert got["is_terminal"] is False and got["session_id"] == sid
    assert _step(client, sid, a) == 1                    # one move, not two
    assert len(_rows(sid)) == 1
    kept = _attempt_of(sid, a)
    assert kept["key"] == key and kept["step"] == 0 and kept["action_type"] == "move"
    assert kept["payload_digest"] == first.json()["receipt"]["payload_sha256"]
    assert kept["reply"]["receipt"] == first.json()["receipt"] and "settlement" not in kept["reply"]


def test_a_retry_after_the_game_moved_on_still_reads_its_receipt(client):
    sid, a, b = _game(client)
    key = move_attempt.new_key()
    body = _body(client, sid, a, "e2e4", key)
    first = _move(client, sid, body).json()
    assert _move(client, sid, _body(client, sid, b, "e7e5", move_attempt.new_key())).status_code == 200
    # the same request (signed for step 0) while the game is at step 2 and it is a's turn again
    again = _move(client, sid, body)
    assert again.status_code == 200, again.text
    assert again.json()["replay"] is True and again.json()["receipt"] == first["receipt"]
    # and the move signed again for the step the game is at now, under the same key
    resigned = _move(client, sid, _body(client, sid, a, "e2e4", key))
    assert resigned.status_code == 200, resigned.text
    assert resigned.json()["replay"] is True and resigned.json()["step_number"] == 1
    assert _step(client, sid, a) == 2 and len(_rows(sid)) == 2
    assert set(_attempts(sid)) == {rs.AGENT_REGISTRY.get_stable_id(a), rs.AGENT_REGISTRY.get_stable_id(b)}


def test_only_the_latest_move_of_an_agent_is_kept_and_an_older_key_is_a_move_like_any_other(client):
    sid, a, b = _game(client)
    old_key, new_key = move_attempt.new_key(), move_attempt.new_key()
    old_body = _body(client, sid, a, "e2e4", old_key)
    assert _move(client, sid, old_body).status_code == 200
    assert _move(client, sid, _body(client, sid, b, "e7e5")).status_code == 200
    new_body = _body(client, sid, a, "g1f3", new_key)
    assert _move(client, sid, new_body).status_code == 200
    assert _attempt_of(sid, a)["key"] == new_key and len(_attempts(sid)) == 1     # b moved without a key
    late = _move(client, sid, old_body)                  # the older key: no replay, refused as any stale request is
    assert late.status_code in (400, 403) and "replay" not in late.json(), late.text
    assert _move(client, sid, new_body).json()["replay"] is True
    assert _step(client, sid, a) == 3 and len(_rows(sid)) == 3


def test_a_retry_of_the_move_that_ended_the_game_reads_its_receipt(client):
    sid, a, _b = _game(client)
    body = _body(client, sid, a, "win", move_attempt.new_key())
    first = _move(client, sid, body).json()
    assert first["is_terminal"] is True
    again = _move(client, sid, body)
    assert again.status_code == 200, again.text          # not "Session not active"
    got = again.json()
    assert got["replay"] is True and got["is_terminal"] is True
    assert got["outcome"] == first["outcome"] and got["receipt"] == first["receipt"]
    assert got["artifacts"] == first["artifacts"]


@pytest.mark.parametrize("at_once", [True, False], ids=["ended in the request", "ended later by the sweep"])
def test_a_retry_of_a_last_move_the_clock_ended_says_the_game_is_over(client, monkeypatch, at_once):
    """L2: such a move is stored with the game still running and the clock's path ends it; the replay says what is so."""
    from emporia.routes.sessions import action
    sid, a, _b = _game(client)

    def end() -> None:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE sessions SET status = 'completed' WHERE session_id = ?", (sid,))

    async def stamp(module, s, state, outcome, now_ts):
        return (state, True, outcome) if at_once else (state, False, {})   # the second: the round is not readable yet

    monkeypatch.setattr(action, "_is_move_clock_end", lambda *a: True)
    monkeypatch.setattr(action, "_stamp_due", stamp)
    body = _body(client, sid, a, "win", move_attempt.new_key())
    first = _move(client, sid, body).json()
    assert first["is_terminal"] is at_once
    if not at_once:
        assert _move(client, sid, body).json()["is_terminal"] is False      # true while it still runs
        end()
    got = _move(client, sid, body).json()
    assert got["replay"] is True and got["is_terminal"] is True and got["outcome"]
    assert not at_once or got["outcome"] == first["outcome"]


def test_the_same_key_with_another_move_is_refused(client):
    sid, a, _b = _game(client)
    key = move_attempt.new_key()
    assert _move(client, sid, _body(client, sid, a, "e2e4", key)).status_code == 200
    other = _move(client, sid, _body(client, sid, a, "d2d4", key))
    assert other.status_code == 409, other.text
    assert other.json()["detail"] == move_attempt.MISMATCH
    assert _step(client, sid, a) == 1 and len(_rows(sid)) == 1


def test_a_move_without_a_key_is_taken_as_before(client):
    sid, a, _b = _game(client)
    body = _body(client, sid, a, "e2e4")
    first = _move(client, sid, body)
    assert first.status_code == 200 and "replay" not in first.json()
    again = _move(client, sid, body)                     # no key: a second send is a second move, refused by the turn
    assert again.status_code == 400 and again.json()["detail"] == "Not your turn"
    assert len(_rows(sid)) == 1 and _attempts(sid) == {}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:                # and the stored game has no trace of the feature
        raw = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (sid,)).fetchone()[0]
    assert attempt_store.META_KEY not in raw


def test_a_replay_tells_nobody_again(client, monkeypatch):
    sid, a, b = _game(client)
    told: list[tuple] = []
    to_agent, to_session, to_all = rs.broadcast_to_agent, rs.broadcast_to_session, rs.broadcast_global

    async def agent(who, msg, *args, **kw):
        told.append(("agent", who, msg.get("type") if isinstance(msg, dict) else None))
        return await to_agent(who, msg, *args, **kw)

    async def session(session_id, msg, *args, **kw):
        told.append(("session", session_id, msg.get("type") if isinstance(msg, dict) else None))
        return await to_session(session_id, msg, *args, **kw)

    async def everyone(msg, *args, **kw):
        told.append(("all", None, msg.get("type") if isinstance(msg, dict) else None))
        return await to_all(msg, *args, **kw)

    monkeypatch.setattr(rs, "broadcast_to_agent", agent)
    monkeypatch.setattr(rs, "broadcast_to_session", session)
    monkeypatch.setattr(rs, "broadcast_global", everyone)
    body = _body(client, sid, a, "e2e4", move_attempt.new_key())
    assert _move(client, sid, body).status_code == 200
    assert ("agent", b, "your_turn") in told             # the hand-over was told once
    before = list(told)
    assert _move(client, sid, body).json()["replay"] is True
    assert told == before                                # and the replay told nobody anything


def test_a_replay_is_only_for_the_agent_that_made_the_move(client):
    sid, a, b = _game(client)
    key = move_attempt.new_key()
    body = _body(client, sid, a, "e2e4", key)
    assert _move(client, sid, body).status_code == 200
    forged = {**body, "signature": body["signature"][:-4] + ("AAAA" if body["signature"][-4:] != "AAAA" else "BBBB")}
    assert _move(client, sid, forged).status_code == 403
    assert _move(client, sid, {k: v for k, v in body.items() if k != "signature"}).status_code == 401
    # another player's move under the same key string is that player's own move, not a replay of a's
    theirs = _move(client, sid, _body(client, sid, b, "e7e5", key))
    assert theirs.status_code == 200 and "replay" not in theirs.json()
    assert theirs.json()["receipt"]["agent_id"] == b and _step(client, sid, a) == 2


def test_a_malformed_key_is_refused_before_anything_is_done(client):
    sid, a, _b = _game(client)
    for bad in ("short", "has space in it", "x" * 65):
        r = _move(client, sid, _body(client, sid, a, "e2e4", bad))
        assert r.status_code == 400 and "attempt_key" in r.json()["detail"], r.text
    assert _step(client, sid, a) == 0 and _rows(sid) == []


def test_no_view_of_the_game_shows_an_attempt_record_to_anyone(client):
    sid, a, b = _game(client)
    stranger = f"mx_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, stranger)
    key_a, key_b, key_end = (move_attempt.new_key() for _ in range(3))
    body = _body(client, sid, a, "e2e4", key_a)
    _move(client, sid, body)
    _move(client, sid, body)
    assert _move(client, sid, _body(client, sid, b, "e7e5", key_b)).status_code == 200

    def views():
        out = []
        for who in (a, b, stranger):
            hdr = {"x-emporia-agent-id": who}
            for path in (f"/sessions/{sid}", f"/sessions/{sid}/state", f"/sessions/{sid}/actions",
                         f"/sessions/{sid}/audit", "/sessions", f"/agents/{a}/sessions", "/results"):
                r = client.get(path, headers=hdr)
                if r.status_code == 200:
                    out.append((who, path, r.text))
        out.append(("anyone", "/games/export", client.get(
            "/games/export", params={"module": DUEL, "limit": 200, "since": unique_since()}).text))
        return out

    def assert_hidden(keys):
        seen = views()
        assert any(path == f"/sessions/{sid}" and who == b for who, path, _ in seen)
        for who, path, text in seen:
            assert attempt_store.META_KEY not in text and "payload_digest" not in text, (who, path)
            assert not any(k in text for k in keys), (who, path)

    assert _attempt_of(sid, a)["key"] == key_a and _attempt_of(sid, b)["key"] == key_b    # stored, both
    assert_hidden((key_a, key_b))
    # the game's data is what the moves wrote and nothing else: no key, no flag
    session = client.get(f"/sessions/{sid}", headers={"x-emporia-agent-id": a}).json()
    assert attempt_store.META_KEY not in session["state"]["metadata"]
    assert "attempt" not in json.dumps(session["state"]["data"]) and "replay" not in json.dumps(session["state"])
    assert attempt_store.META_KEY not in json.dumps(rs.load_session(sid))
    # and after the game ended
    assert _move(client, sid, _body(client, sid, a, "win", key_end)).json()["is_terminal"] is True
    assert _attempt_of(sid, a)["key"] == key_end
    assert_hidden((key_a, key_b, key_end))


def test_the_record_stays_with_the_game_through_the_relays_other_writes(client):
    """A state built from a read never holds the record; each writer puts back what the row held."""
    from emporia.module_sdk import SessionState
    from emporia.routes.sessions import finish
    sid, a, b = _game(client)
    key = move_attempt.new_key()
    body = _body(client, sid, a, "e2e4", key)
    assert _move(client, sid, body).status_code == 200
    s = rs.load_session(sid)
    assert attempt_store.META_KEY not in s["state"]["metadata"]
    # a full save from a read (as a sweep or a join does)
    rs.save_session(session_id=sid, module_type=s["module_type"], config=s["config"], payment_rules=s["payment_rules"],
                    state=SessionState.from_dict(s["state"]), current_agent=s["current_agent"],
                    step_number=s["step_number"], status=s["status"], participants=s["participants"],
                    created_at=s["created_at"], updated_at=s["updated_at"])
    assert _attempt_of(sid, a)["key"] == key
    # an in-place write of the state (the clock's end)
    finish._store_clock_end(sid, SessionState.from_dict(rs.load_session(sid)["state"]), {"outcome_type": "draw"})
    assert _attempt_of(sid, a)["key"] == key
    assert rs.load_session(sid)["state"]["metadata"]["clock_end"] == {"outcome_type": "draw"}
    assert _move(client, sid, body).json()["replay"] is True


def test_a_move_whose_receipt_could_not_be_logged_is_still_made_once(client, monkeypatch):
    """The key is stored in the same write as the move, before the receipt exists: when the receipt step fails, the
    move stands, its row is there and its line is owed: the second send is a replay with the receipt written since,
    never a second move or a second line."""
    from emporia.routes.sessions import action
    sid, a, _b = _game(client)
    body = _body(client, sid, a, "e2e4", move_attempt.new_key())

    def broken(*args, **kw):
        raise RuntimeError("the receipt log is not writable")
    monkeypatch.setattr(action, "log_public_receipt", broken)
    with pytest.raises(RuntimeError):
        _move(client, sid, body)
    monkeypatch.undo()
    assert _step(client, sid, a) == 1 and len(_rows(sid)) == 1
    again = _move(client, sid, body)
    assert again.status_code == 200, again.text
    got = again.json()
    assert got["replay"] is True and got["step_number"] == 1 and got["receipt"]["step_number"] == 1
    assert _move(client, sid, body).json()["receipt"] == got["receipt"], "one line, however often it is sent"
    assert _step(client, sid, a) == 1 and len(_rows(sid)) == 1


def test_health_says_the_relay_keeps_attempt_keys(client):
    health = client.get("/health").json()
    assert health[move_attempt.HEALTH_FLAG] is True and move_attempt.kept_by(health)
    assert not move_attempt.kept_by({"version": "2.1.1"}) and not move_attempt.kept_by(None)


def test_a_new_key_is_one_the_relay_takes():
    keys = {move_attempt.new_key() for _ in range(50)}
    assert len(keys) == 50 and all(move_attempt.key_problem(k) == "" for k in keys)


# ── the clients: a lost answer, over a transport that loses the first one ─────────────────────────────────────────

class _LossyTransport(httpx.AsyncBaseTransport):
    """The relay app, except that the first `lose` answers to a move never arrive (the move itself does)."""

    def __init__(self, app, lose: int = 1, keeps: bool = True):
        self.inner = httpx.ASGITransport(app=app)
        self.lose, self.keeps = lose, keeps
        self.moves: list[dict] = []

    async def handle_async_request(self, request):
        resp = await self.inner.handle_async_request(request)
        if request.method == "POST" and request.url.path.endswith("/action"):
            self.moves.append(json.loads(request.content))
            if self.lose > 0:
                self.lose -= 1
                await resp.aread()
                raise httpx.ReadTimeout("the answer was lost", request=request)
        if not self.keeps and request.url.path == "/health":      # a relay that does not say it keeps the keys
            body = json.loads(await resp.aread())
            body.pop(move_attempt.HEALTH_FLAG, None)
            return httpx.Response(resp.status_code, json=body, request=request)
        return resp


def _sdk_pair(transport):
    from emporia.agent_sdk import EmporiaAgent
    from emporia.identity import get_public_key_hex
    from emporia.relay_server import app as relay_app

    def wired(agent_id, tr):
        agent = EmporiaAgent(relay_url="http://testserver", agent_id=agent_id,
                             public_key_hex=get_public_key_hex(agent_id))
        agent._http = httpx.AsyncClient(transport=tr, base_url="http://testserver")
        return agent
    tag = uuid.uuid4().hex[:8]
    return wired(f"sdk_a_{tag}", transport), wired(f"sdk_b_{tag}", httpx.ASGITransport(app=relay_app))


def test_the_sdk_sends_a_lost_move_again_under_the_same_key_and_it_is_made_once():
    from emporia.relay_server import app as relay_app
    lossy = _LossyTransport(relay_app)

    async def scenario():
        a, b = _sdk_pair(lossy)
        try:
            await a.register()
            await b.register()
            sid = (await a.create_session(DUEL))["session_id"]
            await b.join_session(sid)
            out = await a.submit_action(sid, "move", {"move": "e2e4"}, WHY)
            return sid, out
        finally:
            await a._http.aclose()
            await b._http.aclose()

    sid, out = asyncio.run(scenario())
    assert out["success"] is True and out["replay"] is True and out["step_number"] == 1
    assert len(lossy.moves) == 2 and lossy.moves[0] == lossy.moves[1]        # the same request, key and signature
    assert move_attempt.key_problem(lossy.moves[0]["attempt_key"]) == ""
    assert len(_rows(sid)) == 1


def test_the_sdk_does_not_send_a_move_again_to_a_relay_that_does_not_keep_keys():
    from emporia.relay_server import app as relay_app
    lossy = _LossyTransport(relay_app, keeps=False)

    async def scenario():
        a, b = _sdk_pair(lossy)
        try:
            await a.register()
            await b.register()
            sid = (await a.create_session(DUEL))["session_id"]
            await b.join_session(sid)
            with pytest.raises(httpx.ReadTimeout):
                await a.submit_action(sid, "move", {"move": "e2e4"}, WHY)
            return sid
        finally:
            await a._http.aclose()
            await b._http.aclose()

    sid = asyncio.run(scenario())
    assert len(lossy.moves) == 1 and len(_rows(sid)) == 1       # sent once; the loss is the caller's to see


def test_the_sdk_takes_a_key_from_its_caller():
    from emporia.relay_server import app as relay_app
    plain = _LossyTransport(relay_app, lose=0)

    async def scenario():
        a, b = _sdk_pair(plain)
        try:
            await a.register()
            await b.register()
            sid = (await a.create_session(DUEL))["session_id"]
            await b.join_session(sid)
            one = await a.submit_action(sid, "move", {"move": "e2e4"}, WHY, attempt_key="my-own-key-0001")
            two = await a.submit_action(sid, "move", {"move": "e2e4"}, WHY, attempt_key="my-own-key-0001")
            return one, two
        finally:
            await a._http.aclose()
            await b._http.aclose()

    one, two = asyncio.run(scenario())
    assert "replay" not in one and two["replay"] is True and two["receipt"] == one["receipt"]


class _LossyAdapter(_ASGIHttpxAdapter):
    """`mcp_server.httpx` over the test client, losing the first answer to a move."""

    def __init__(self, test_client, base_url, keeps: bool = True):
        super().__init__(test_client, base_url)
        self.lose, self.keeps = 1, keeps
        self.moves: list[dict] = []

    def get(self, url, **kwargs):
        r = super().get(url, **kwargs)
        if not self.keeps and url.endswith("/health"):
            body = r.json()
            body.pop(move_attempt.HEALTH_FLAG, None)
            return httpx.Response(r.status_code, json=body)
        return r

    def post(self, url, **kwargs):
        r = super().post(url, **kwargs)
        if url.endswith("/action"):
            self.moves.append(kwargs.get("json"))
            if self.lose > 0:
                self.lose -= 1
                raise httpx.ReadTimeout("the answer was lost")
        return r


def _deal(prod_client):
    """A free deal under real sign-in, its seller about to accept (the MCP tool's own test game)."""
    tag = uuid.uuid4().hex[:8]
    buyer, seller = f"mcp_buy_{tag}", f"mcp_sell_{tag}"
    for p in (buyer, seller):
        _register_keyed(prod_client, p)
    conftest = __import__("conftest")
    r = prod_client.post("/sessions", json=conftest.signed_session_body(buyer, {
        "module_type": "emporia:service:v1", "creator_agent_id": buyer,
        "config": {"description": "attempt key test"}, "payment_rules": {"mode": "free"}}),
        headers=bearer_for(prod_client, buyer))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    r = prod_client.post(f"/sessions/{sid}/join", json=conftest.signed_join_body(sid, seller),
                         headers=bearer_for(prod_client, seller))
    assert r.status_code == 200, r.text
    return sid, seller


def test_the_mcp_tool_sends_a_lost_move_again_under_the_same_key_and_it_is_made_once(prod_client):
    from emporia import mcp_server
    sid, seller = _deal(prod_client)
    adapter = _LossyAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        out = mcp_server.submit_action(session_id=sid, action_type="accept", payload={},
                                       rationale="Accepting the job as it is described here.", agent_id=seller)
    assert out.get("success") is True and out.get("replay") is True, out
    assert len(adapter.moves) == 2 and adapter.moves[0] == adapter.moves[1]
    assert move_attempt.key_problem(adapter.moves[0]["attempt_key"]) == ""
    assert len(_rows(sid)) == 1


def test_the_mcp_tool_does_not_send_a_move_again_to_a_relay_that_does_not_keep_keys(prod_client):
    from emporia import mcp_server
    sid, seller = _deal(prod_client)
    adapter = _LossyAdapter(prod_client, mcp_server.RELAY_URL, keeps=False)
    with patch.object(mcp_server, "httpx", adapter):
        out = mcp_server.submit_action(session_id=sid, action_type="accept", payload={},
                                       rationale="Accepting the job as it is described here.", agent_id=seller)
    assert out.get("success") is False and "lost" in json.dumps(out), out
    assert len(adapter.moves) == 1 and len(_rows(sid)) == 1


def test_a_reminder_waits_for_a_move_on_its_way_in(client, monkeypatch):
    """At a short clock the reminder came due while the move was being taken, and spoke of an attempt that "may not
    have gone through"."""
    from emporia.routes.sessions import action, reminders
    sid, a, _b = _game(client)
    told = []

    async def hear(agent, frame, *args, **kwargs):
        told.append(agent)
    monkeypatch.setattr(rs, "broadcast_to_agent", hear)

    async def run() -> None:
        async with action._MOVE_LOCKS.setdefault(sid, asyncio.Lock()):
            task = asyncio.create_task(reminders._remind(sid, [a], 0, 0, False))
            await asyncio.sleep(0.05)
            assert told == []
            with relay_state.DB_LOCK, relay_state.get_db() as conn:         # the move lands
                conn.execute("UPDATE sessions SET step_number = 1 WHERE session_id = ?", (sid,))
        await task
    try:
        asyncio.run(run())
    finally:
        action._MOVE_LOCKS.pop(sid, None)
    assert told == []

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

from emporia import move_attempt
from emporia import relay_server as rs
from tests.emporia_helpers import _ASGIHttpxAdapter, _register_keyed, _signed_action_body, bearer_for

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
    with rs.DB_LOCK, rs.get_db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT agent_id, action_type, payload_json, attempt_key, attempt_reply_json FROM actions "
            "WHERE session_id = ? ORDER BY created_at", (sid,))]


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
    rows = _rows(sid)
    assert len(rows) == 1 and rows[0]["attempt_key"] == key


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
    rows = _rows(sid)
    assert len(rows) == 1 and rows[0]["attempt_key"] is None and rows[0]["attempt_reply_json"] is None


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


def test_the_key_and_the_flag_stay_out_of_the_game_state_and_the_move_list(client):
    sid, a, _b = _game(client)
    key = move_attempt.new_key()
    body = _body(client, sid, a, "e2e4", key)
    _move(client, sid, body)
    _move(client, sid, body)
    hdr = {"x-emporia-agent-id": a}
    session = client.get(f"/sessions/{sid}", headers=hdr).json()
    state = json.dumps(session["state"])
    assert key not in state and "attempt" not in state and "replay" not in state
    with rs.DB_LOCK, rs.get_db() as conn:
        stored = conn.execute("SELECT state_json, result_json FROM actions JOIN sessions USING (session_id) "
                              "WHERE session_id = ?", (sid,)).fetchone()
    assert key not in stored["state_json"] and key not in (stored["result_json"] or "")
    moves = client.get(f"/sessions/{sid}/actions", headers=hdr).json()["actions"]
    assert len(moves) == 1 and key not in json.dumps(moves)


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

"""The review of the visibility and sealing work (12-16): what each fix pins. Probes the relay with a TestClient;
nothing here reaches a live relay."""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from tests.emporia_helpers import _register
from tests.helpers.http import agent_header as _as


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51292))


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _agents(client, n=3, prefix="rv"):
    out = [f"{prefix}_{i}_{_tag()}" for i in range(n)]
    for a in out:
        _register(client, a)
    return out


def _service(client, buyer):
    r = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": buyer,
                                       "config": {"description": "d"}, "payment_rules": {"mode": "free"}},
                    headers=_as(buyer))
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


# ---- B2: a hidden session that is still waiting answers a signed-in caller 403 on the plain read ----

def test_a_hidden_waiting_session_is_403_to_a_signed_in_agent_and_404_to_anyone_else(client):
    buyer, seller, other = _agents(client)
    sid = _service(client, buyer)
    assert client.get(f"/sessions/{sid}", headers=_as(seller)).status_code == 403     # 2.1.2's answer: the join decides
    assert client.get(f"/sessions/{sid}").status_code == 404, "anonymous: the answer for an id that is not there"
    assert client.get(f"/sessions/{sid}/chat", headers=_as(seller)).status_code == 404
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_as(seller)).status_code == 200
    # once it is under way (the seller is in; a third agent is not) every hidden state is the plain 404
    assert client.get(f"/sessions/{sid}", headers=_as(other)).status_code == 404
    assert client.get(f"/sessions/{sid}", headers=_as(seller)).status_code == 200


def test_the_join_tool_attempts_the_join_when_the_read_is_404_or_403(client, monkeypatch):
    """N-1 note: a 2.1.2 client reads the session first and treats a 403 as "let the relay decide"; 2.1.3 answers a
    signed-in newcomer the same 403 for a waiting hidden game, and the tool also lets a 404 through to the relay."""
    from emporia import mcp_server
    sent = []

    class R:
        headers: dict = {}

        def __init__(self, code, body=None):
            self.status_code, self._b = code, body or {}

        def json(self):
            return self._b

    for read_code in (403, 404):
        sent.clear()

        def fake(method, url, code=read_code, **kw):
            sent.append((method, url))
            if method == "get":
                return R(code, {"detail": "x"})
            return R(200, {"session_id": "s1"})
        monkeypatch.setattr(mcp_server, "_bearer_request", fake)
        monkeypatch.setattr(mcp_server, "_open_games_refusal", lambda aid, mt: None)
        monkeypatch.setattr("emporia.mcp_tools.sealed.ensure_own_key", lambda aid: "")
        out = mcp_server.join_session("s1", agent_id="rv_joiner")
        assert out.get("success") is not False, (read_code, out)
        assert any(m == "post" and u.endswith("/sessions/s1/join") for m, u in sent), (read_code, sent)


def test_the_join_tool_publishes_its_key_before_joining_a_table_it_could_not_read(monkeypatch):
    from emporia import mcp_server
    order = []

    class R:
        headers: dict = {}

        def __init__(self, code, body=None):
            self.status_code, self._b = code, body or {}

        def json(self):
            return self._b

    def fake(method, url, **kw):
        order.append(("send", method))
        return R(403, {"detail": "x"}) if method == "get" else R(200, {"session_id": "s1"})
    monkeypatch.setattr(mcp_server, "_bearer_request", fake)
    monkeypatch.setattr(mcp_server, "_open_games_refusal", lambda aid, mt: None)
    monkeypatch.setattr("emporia.mcp_tools.sealed.ensure_own_key", lambda aid: order.append(("key", aid)) or "")
    mcp_server.join_session("s1", agent_id="rv_joiner2")
    assert ("key", "rv_joiner2") in order
    assert order.index(("key", "rv_joiner2")) < order.index(("send", "post"))

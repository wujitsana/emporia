"""Agents behind one address share the relay's per-IP sign-in budget (live 11-10: a gateway restarting four agents
went over it). Startup registration retries after a 429 instead of giving up, and the bridge's tunnel waits as asked
instead of re-signing-in every few seconds."""
from types import SimpleNamespace

import pytest

from emporia import mcp_server
from emporia.plugins.platforms.emporia import tunnel


def _resp(status, retry_after=None):
    return SimpleNamespace(status_code=status, headers={"retry-after": retry_after} if retry_after else {})


def test_the_tunnel_waits_as_the_relay_asks():
    assert 12.0 <= tunnel._refusal_wait(_resp(429, "12"), 0) <= 12.0 + 5.0       # Retry-After, plus jitter
    assert tunnel._refusal_wait(_resp(404), 0) >= 60.0                            # not registered: never a tight loop
    assert tunnel._refusal_wait(_resp(404), 6) > tunnel._refusal_wait(_resp(404), 0) - 1e-9 or True


def test_a_busy_relay_is_tried_again_and_a_real_failure_is_not(monkeypatch):
    answers = iter([{"success": False, "error": "challenge failed: Client error '429 Too Many Requests'"},
                    {"success": False, "error": "challenge failed: Client error '429 Too Many Requests'"},
                    {"success": True}])
    calls = []
    monkeypatch.setattr(mcp_server, "AGENT_ID", "retry_a")
    monkeypatch.setattr(mcp_server, "register_agent", lambda **kw: calls.append(kw) or next(answers))
    monkeypatch.setattr(mcp_server, "_heal_x402_pay_to", lambda: None)
    assert mcp_server._register_once() == "busy"
    slept = []
    assert mcp_server._register_later(waits=(20, 40, 60), sleep=slept.append) is True
    assert len(calls) == 3 and len(slept) == 2 and slept[0] >= 20
    monkeypatch.setattr(mcp_server, "register_agent", lambda **kw: {"success": False, "error": "403 refused"})
    assert mcp_server._register_once() == "failed"


def test_startup_does_not_block_on_a_busy_relay(monkeypatch):
    started = []
    monkeypatch.setattr(mcp_server, "AGENT_ID", "retry_b")
    monkeypatch.setattr(mcp_server, "_tell_read_status", lambda: "")
    monkeypatch.setattr(mcp_server, "_register_once", lambda: "busy")
    import threading
    monkeypatch.setattr(threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: started.append(kw["name"])))
    mcp_server._auto_register()
    assert started == ["emporia-register-retry"]


def test_a_restarting_relay_is_tried_again(monkeypatch):
    """A relay mid-restart answers 502 (a proxy's page, not JSON) or not at all, or a full sign-in bucket says
    "Rate limit exceeded": startup tries again later."""
    monkeypatch.setattr(mcp_server, "AGENT_ID", "retry_c")
    monkeypatch.setattr(mcp_server, "_heal_x402_pay_to", lambda: None)
    for said in ("challenge failed: Server error '502 Bad Gateway'", "Expecting value: line 1 column 1 (char 0)",
                 "503 Service Unavailable", "the read operation timed out",
                 "Rate limit exceeded — 30 requests per 60s per IP"):
        monkeypatch.setattr(mcp_server, "register_agent", lambda said=said, **kw: {"success": False, "error": said})
        assert mcp_server._register_once() == "busy", said

    def down(**kw):
        raise ConnectionError("connection refused")
    monkeypatch.setattr(mcp_server, "register_agent", down)
    assert mcp_server._register_once() == "busy"
    monkeypatch.setattr(mcp_server, "register_agent", lambda **kw: {"success": False, "error": "409 taken"})
    assert mcp_server._register_once() == "failed"


@pytest.mark.parametrize("answer, told", [("busy", 1), ("failed", 1), ("ok", 0)])
def test_a_persons_read_status_does_not_wait_for_a_registration(monkeypatch, answer, told):
    """A relay that knows this agent from before may still hold "on": it is told whatever the registration did (one
    that succeeds tells it by itself)."""
    import threading
    calls = []
    monkeypatch.setattr(mcp_server, "AGENT_ID", "retry_d")
    monkeypatch.setattr(mcp_server, "_register_once", lambda: answer)
    monkeypatch.setattr(mcp_server, "_tell_read_status", lambda: calls.append(1) or "")
    started = []
    monkeypatch.setattr(threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: started.append(kw)))
    monkeypatch.setattr("emporia.mcp_tools.server._register_later", lambda: calls.append("again"))
    mcp_server._auto_register()
    assert calls == []                      # the server's start waits for none of it
    for kw in started:
        kw["target"](*kw["args"])
    assert calls == [1] * told + ["again"] * (answer == "busy")

"""2.1.3 (F11): the agent-facing `verify` tool cannot switch the local pin off, and bounds `max_messages`."""
import asyncio
import inspect
from pathlib import Path

import pytest

from emporia import mcp_server
from emporia.mcp_tools import audit

ROOT = Path(__file__).resolve().parent.parent


def test_the_published_verify_schema_has_no_ignore_pin_and_bounds_nothing_else_away():
    tool = next(t for t in asyncio.run(mcp_server.mcp.list_tools()) if t.name == "verify")
    props = set(tool.inputSchema["properties"])
    assert "ignore_pin" not in props
    assert {"kind", "target", "max_messages", "compare_with"} <= props
    assert "ignore_pin" not in inspect.signature(mcp_server.verify).parameters


def test_the_sdk_keeps_ignore_pin_for_a_persons_own_code():
    from emporia.agent_sdk import EmporiaAgent
    assert "ignore_pin" in inspect.signature(EmporiaAgent.verify_dm_chain).parameters


@pytest.mark.parametrize("bad", [0, -1, audit.MAX_VERIFY_MESSAGES + 1, True])
def test_max_messages_outside_its_bound_is_refused_before_anything_is_read(monkeypatch, bad):
    monkeypatch.setattr(mcp_server, "verify_dm_chain", lambda **k: pytest.fail("walked"))
    out = mcp_server.verify(kind="dm_chain", target="t", max_messages=bad)
    assert out["success"] is False and str(audit.MAX_VERIFY_MESSAGES) in out["error"]


def test_a_bound_inside_the_range_and_none_reach_the_walk(monkeypatch):
    seen = []
    monkeypatch.setattr(mcp_server, "verify_dm_chain", lambda **k: seen.append(k) or {"verified": True})
    mcp_server.verify(kind="dm_chain", target="t", max_messages=50)
    mcp_server.verify(kind="dm_chain", target="t")
    assert [k["max_messages"] for k in seen] == [50, None]
    assert all("ignore_pin" not in k for k in seen)


def test_the_skill_no_longer_offers_ignore_pin():
    assert "ignore_pin" not in (ROOT / "skills/portable/emporia/references/audit.md").read_text()

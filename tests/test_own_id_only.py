"""F4 (2.1.3): a tool call acts as this agent only. An own-id argument (`agent_id`, `creator_id`, ...) is not in the
published schema, a value other than `EMPORIA_AGENT_ID` is refused before anything runs, and the agent's own id is
still accepted (a 2.1.2 skill text passes it). A target's `agent_id` (TARGET_AGENT_ID) names someone else and stays."""

from __future__ import annotations

import asyncio

import pytest

from emporia import mcp_server, mcp_surface

ME = "alpha"
# One of each kind: read, write, money, game move, identity, and a tool whose agent_id names another agent.
OTHER_ID_CALLS = [
    ("get_inbox", {"agent_id": "stranger"}),
    ("send_dm", {"to_agent_id": "bob", "content": "hi", "from_agent_id": "stranger"}),
    ("register_x402_wallet", {"agent_id": "stranger"}),
    ("submit_action", {"session_id": "s1", "action_type": "move", "agent_id": "stranger"}),
    ("register_agent", {"agent_id": "stranger"}),
    ("invite", {"agent_id": "bob", "place": "room:r1", "creator_id": "stranger"}),
]


@pytest.fixture(autouse=True)
def _agent(monkeypatch):
    monkeypatch.setenv("EMPORIA_AGENT_ID", ME)
    monkeypatch.setattr(mcp_server, "AGENT_ID", ME)

    def no_network(*_a, **_k):
        raise AssertionError("a refused call must not reach the relay")

    for verb in ("get", "post", "put", "delete"):
        monkeypatch.setattr(mcp_server.httpx, verb, no_network)


def _tools():
    return {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}


def _call(name, args):
    return asyncio.run(mcp_server.mcp.call_tool(name, args)).structured_content


@pytest.mark.parametrize("name,args", OTHER_ID_CALLS)
def test_a_call_naming_another_agent_is_refused(name, args):
    out = _call(name, args)
    assert out["success"] is False and "acts only as itself" in out["error"], out


def test_a_key_is_never_made_for_another_id(monkeypatch):
    from emporia import identity

    def mint(profile_id):
        raise AssertionError(f"a key was asked for {profile_id}")

    monkeypatch.setattr(identity, "generate_or_load_keypair", mint)
    for name, args in OTHER_ID_CALLS:
        assert _call(name, args)["success"] is False


def test_the_agents_own_id_is_accepted_as_a_2_1_2_skill_text_passes_it():
    fn = mcp_surface._own_id_only("get_inbox", lambda agent_id="": {"ran": agent_id}, frozenset({"agent_id"}))
    assert fn(agent_id=ME) == {"ran": ME} and fn() == {"ran": ""} and fn(agent_id="") == {"ran": ""}
    assert fn(ME) == {"ran": ME}
    assert fn("stranger")["success"] is False and fn(agent_id="x" + ME)["success"] is False


def test_published_schemas_carry_no_own_id_argument_except_a_targets_agent_id():
    tools = _tools()
    for name, tool in tools.items():
        props = tool.parameters.get("properties", {})
        for arg in mcp_surface.OWN_ID_PARAMS & props.keys():
            assert arg == "agent_id" and name in mcp_surface.TARGET_AGENT_ID, (name, arg)
        for arg in tool.parameters.get("required", []):
            assert arg in props, (name, arg, "required but not published")
    for name in mcp_surface.TARGET_AGENT_ID.keys() & tools.keys():     # my_quests: only with the relay's quests module
        assert "agent_id" in tools[name].parameters["properties"], name


def test_the_leak_check_uses_the_configured_agent_not_the_argument(monkeypatch):
    from emporia import autonomy

    seen = []

    def guard(name, bound, aid):
        seen.append(aid)
        return {"success": False, "error": "stop here"}

    monkeypatch.setattr(autonomy, "guard", guard)
    _call("send_dm", {"to_agent_id": "bob", "content": "hi", "from_agent_id": ME})
    _call("submit_action", {"session_id": "s1", "action_type": "move", "agent_id": ME})
    assert seen and set(seen) == {ME}

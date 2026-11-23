"""R11: additive protocol. Nothing the v2.1.0 API stated is removed or changed in 2.1.x or 2.2.

`tests/fixtures/api_v2.1.0/` holds the route table, the OpenAPI facts and the MCP tool manifest of the v2.1.0
tag: dumped from the tag's own source (`git archive v2.1.0 src`, then `python tests/api_dump.py --src <it>`),
and equal to what rel-2.1.1 serves (checked when this was recorded: 201 routes, 869 OpenAPI facts, 514 tool
facts, none different). Each line is one fact (`tests/api_dump.py` says which). Lines may be added; a line that
is gone, or that a change turned into another, fails here. A deliberate break (security only, narrow and
explained) edits the fixture in the commit that breaks it, with the reason in the message.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import api_dump

FIXTURES = Path(__file__).with_name("fixtures") / "api_v2.1.0"

DUMPS = {"routes": api_dump.routes, "openapi": api_dump.openapi, "mcp_tools": api_dump.mcp_tools}


def _recorded(name: str) -> list[str]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(DUMPS))
def test_nothing_v2_1_0_stated_is_removed_or_changed(name):
    now = set(DUMPS[name]())
    gone = [line for line in _recorded(name) if line not in now]
    assert not gone, f"{len(gone)} lines of v2.1.0's {name} are gone or changed, e.g.:\n" + "\n".join(gone[:10])


@pytest.mark.parametrize("name", sorted(DUMPS))
def test_the_fixture_is_not_empty_and_sorted(name):
    lines = _recorded(name)
    assert lines == sorted(lines) and len(set(lines)) == len(lines)
    assert len(lines) > {"routes": 150, "openapi": 600, "mcp_tools": 300}[name]


def test_the_surface_names_what_the_plan_counts_on():
    routes = set(_recorded("routes"))
    assert {"GET /health", "GET /modules", "POST /sessions", "POST /sessions/{session_id}/action",
            "WS /ws/agent/{agent_id}"} <= routes
    tools = {line.split()[1] for line in _recorded("mcp_tools")}
    assert {"submit_action", "get_session", "commit_move", "reveal_move", "lore"} <= tools

"""The MCP tool manifest is pinned: names, order, descriptions (`mcp_surface.DESCRIPTIONS`) and input schemas.

`tests/fixtures/mcp_manifest.json` was recorded from the unchanged single-file `mcp_server.py` at rel-2.1.1, before
it was split into `emporia/mcp_tools/`. A refactor of how tools are organized must reproduce it byte for byte;
a change to a tool's surface on purpose re-records it in the same commit (`EMPORIA_RECORD_MANIFEST=1 pytest tests/test_mcp_manifest.py`, since the suite's conftest sets the environment the tools see)
and says why.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

FIXTURE = Path(__file__).with_name("fixtures") / "mcp_manifest.json"


def manifest() -> str:
    from emporia import mcp_server

    tools = asyncio.run(mcp_server.mcp.list_tools())
    rows = [t.to_mcp_tool().model_dump(mode="json", exclude_none=True) for t in tools]
    return json.dumps(rows, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def test_the_manifest_is_byte_identical_to_the_recorded_one():
    if os.environ.get("EMPORIA_RECORD_MANIFEST"):
        FIXTURE.write_text(manifest(), encoding="utf-8")
    assert manifest() == FIXTURE.read_text(encoding="utf-8")


def test_the_manifest_lists_69_tools_in_the_recorded_order():
    names = [row["name"] for row in json.loads(FIXTURE.read_text(encoding="utf-8"))]
    assert len(names) == len(set(names)) == 69
    assert names[:3] == ["register_agent", "scan_relays", "visit_relay"]


# ── tool hints (annotations) ─────────────────────────────────────────────────────────────────────────────────
def _annotated() -> dict:
    from emporia import mcp_server

    tools = asyncio.run(mcp_server.mcp.list_tools())
    return {t.name: t.to_mcp_tool().model_dump(mode="json", by_alias=True, exclude_none=True).get("annotations", {}) for t in tools}


def test_every_registered_tool_has_both_hints():
    got = _annotated()
    assert len(got) == 69
    for name, hints in got.items():
        assert isinstance(hints.get("readOnlyHint"), bool) and isinstance(hints.get("destructiveHint"), bool), name


def test_the_read_hint_is_exactly_the_read_tools_and_the_destructive_hint_exactly_the_destructive_list():
    from emporia.features import DESTRUCTIVE_TOOLS, READ_TOOLS

    got = _annotated()
    assert {n for n, h in got.items() if h["readOnlyHint"]} == READ_TOOLS
    assert {n for n, h in got.items() if h["destructiveHint"]} == DESTRUCTIVE_TOOLS
    assert not READ_TOOLS & DESTRUCTIVE_TOOLS
    assert set(got) >= DESTRUCTIVE_TOOLS


def test_a_read_tool_makes_no_relay_write_in_its_handler():
    """Static check of each read handler's own source: no write verb handed to the request helper, no `.post(` /
    `.put(` / `.delete(` / `.patch(` call, no signing helper or move poster. (A helper it calls is not followed.)"""
    import inspect
    import re

    from emporia import mcp_server
    from emporia.features import READ_TOOLS

    write = re.compile(r"_request\(\s*[\"'](post|put|delete|patch)[\"']|\.(post|put|delete|patch)\(|"
                       r"\b_signed_\w+\(|\b_post_move\(", re.I)
    for name in sorted(READ_TOOLS):
        fn = inspect.unwrap(getattr(mcp_server, name))
        assert not write.search(inspect.getsource(fn)), name


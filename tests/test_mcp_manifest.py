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


def test_the_manifest_lists_79_tools_in_the_recorded_order():
    names = [row["name"] for row in json.loads(FIXTURE.read_text(encoding="utf-8"))]
    assert len(names) == len(set(names)) == 79
    assert names[:3] == ["register_agent", "scan_relays", "visit_relay"]


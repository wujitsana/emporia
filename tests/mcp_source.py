"""The MCP server's source, wherever it lives: the facade `mcp_server.py` and the tool modules of `mcp_tools/`.

Source-shape tests used to read the one file; the tools moved into a package (F-F), so they read these instead."""
from __future__ import annotations

from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "src" / "emporia"


def mcp_files() -> list[Path]:
    return [PKG / "mcp_server.py", *sorted((PKG / "mcp_tools").glob("*.py"))]


def mcp_source() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in mcp_files())

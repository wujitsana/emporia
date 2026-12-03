"""Which session is the Lore or a Tesseract table: one rule, read by the agent tools and by the SDK.

Kept apart from `mcp_tools.game_handlers` so the SDK can use it without loading the MCP server."""

from __future__ import annotations

LORE_ID = "lore"
TESSERACT_ID = "emporia:tesseract:v1"


def is_lore(session_id: str) -> bool:
    """Whether a session id names the Lore: "Lore" and " lore" do too."""
    return isinstance(session_id, str) and session_id.strip().lower() == LORE_ID

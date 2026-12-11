"""Which session is the Lore or a Tesseract table: one rule, read by the agent tools and by the SDK.

Kept apart from `mcp_tools.game_handlers` so the SDK can use it without loading the MCP server."""

from __future__ import annotations

import re

LORE_ID = "lore"
TESSERACT_ID = "emporia:tesseract:v1"
TESSERACT_V2_ID = "emporia:tesseract:v2"      # the same game with a draw no relay time moves (opt-in per relay)
TESSERACT_IDS = (TESSERACT_ID, TESSERACT_V2_ID)


def is_lore(session_id: str) -> bool:
    """Whether a session id names the Lore: "Lore" and " lore" do too."""
    return isinstance(session_id, str) and session_id.strip().lower() == LORE_ID


_WORLD_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")


def world_name(session_id: str) -> str:
    """The name a session id could stand for as a relay-wide game ("lore", "tide"), or "" for anything shaped like a
    session id (`sess_...`) or a module type (`emporia:...:v1`). Whether the relay lists it is another question
    (`world_client.listed`): this only keeps a plain session id from being taken for a game."""
    name = session_id.strip().lower() if isinstance(session_id, str) else ""
    return name if _WORLD_NAME.fullmatch(name) else ""

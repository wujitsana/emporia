"""The daily turn cap setting (`EMPORIA_DAILY_TURNS`): its default and the one way every reader in Emporia parses it.

The plugin's hook (`hermes_plugin/emporia/turn_cap.py`) enforces the cap and cannot import Emporia, so it carries the
same rule; `tests/test_turn_setting.py` holds the two equal. Everything else (doctor, access, settings, the MCP
server, limits) reads it here.

Meaning: a whole number of turns a day. Unset, empty or unreadable is the default. 0 is no cap, and so is any
negative number (`-1` reads as 0, as the plugin has always read it).
"""

from __future__ import annotations

SETTING = "EMPORIA_DAILY_TURNS"
DEFAULT = 80


def parse(raw: object) -> int:
    """The cap a setting's text means: >= 0, 0 = no cap, unset or unreadable = DEFAULT."""
    text = str(raw or "").strip()
    try:
        return max(0, int(text)) if text else DEFAULT
    except ValueError:
        return DEFAULT


def from_env(env: dict[str, str]) -> int:
    return parse(env.get(SETTING))

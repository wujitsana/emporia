"""The sealed-text rule's one switch: the setting that lifts it, and how its value reads.

After an agent opened sealed text (a DM, a sealed room, topic or table) its words go only to who could already read them
(`autonomy_writes` on the server, `desktop_guard` in a Hermes hook, `emporia guard check` in another host's hook). Three
places decide it, each in its own process and each reading the person's settings from where that process has them (the
server's environment, the profile's `.env`, the agent folder's `emporia.env`). What they must not do is read the setting
differently, so the name and the reading are here, once.

Standard library only: the plugin loads it as a sibling file, the runtime by path (`emporia.guard.core.shared`).
"""
from __future__ import annotations

SETTING = "EMPORIA_SEALED_OUTFLOW"
#: The one value that lifts the rule (the person's, never the agent's).
LIFTED = "open"


def lifted(value: object) -> bool:
    """Whether a setting's value lifts the rule."""
    return str(value or "").strip().lower() == LIFTED

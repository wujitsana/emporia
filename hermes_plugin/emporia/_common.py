"""What the plugin's modules share: one home for the profile-scoped setting read, the Hermes home, and the
tool names more than one guard names. Imports nothing from Emporia and nothing from the rest of the plugin: it is
loaded as a package module or, in tests and by the dashboard, as a bare file.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Hermes 0.23 names an MCP server's tools mcp__<server>__<tool>; the double underscore keeps a server named
#: emporia_x out.
TOOL_PREFIX = "mcp__emporia__"
#: Hermes's tool for a background process (tools/process_registry.py): its `data` (action write/submit) is typed
#: into the process's stdin, so it is a command like any other.
PROCESS_TOOLS = frozenset({"process_manage", "process"})
#: The file-writing tools (Hermes's and the common editors'): what they write is judged like a command.
FILE_WRITE_TOOLS = frozenset({"write_file", "patch", "edit_file", "create_file", "write", "edit", "str_replace_editor"})


def setting(name: str) -> str:
    """A profile setting, read the way Hermes scopes them (the gateway may serve several profiles; this
    profile's value), else the process environment. Never the .env file itself."""
    try:
        from gateway.platforms._shared import get_scoped_secret
        value = get_scoped_secret(name, "")
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        value = None
    return str(value if value is not None else os.environ.get(name, "")).strip()


def home() -> Path:
    """The Hermes home this call is for (Hermes scopes it per profile and per request), else the default."""
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:  # noqa: BLE001 — any failure falls back to the default Hermes home
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()

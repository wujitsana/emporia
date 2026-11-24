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


def make_folder(path: Path | str) -> Path:
    """Create `path` (parents too, as `mkdir(parents=True, exist_ok=True)` does) under the Hermes home.

    Hermes 0.23.3 and later refuse to bring back the home of a deleted or renamed named profile
    (`hermes_constants.mkdir_under_hermes_home` raises FileNotFoundError, an OSError): a gateway still bound to
    a profile that is gone must not recreate `plugin-data/emporia/`. An older Hermes lacks the function and keeps
    the plain `mkdir`."""
    path = Path(path)
    try:
        from hermes_constants import mkdir_under_hermes_home as guarded
    except ImportError:
        guarded = None
    if guarded is None:
        path.mkdir(parents=True, exist_ok=True)
    else:
        guarded(path)
    return path


def plugin_data(base: Path | None = None) -> Path:
    """The plugin's data folder in the Hermes home (not created): Hermes's own `plugin_data_dir` where it has one and
    the profile still exists, else the same path by hand (an older Hermes; a profile deleted under a live gateway)."""
    try:
        from plugins.plugin_storage import plugin_data_dir
        return Path(plugin_data_dir("emporia"))
    except (ImportError, OSError):
        return (base or home()) / "plugin-data" / "emporia"

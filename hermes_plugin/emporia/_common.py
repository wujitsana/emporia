"""What the plugin's modules share: one home for the profile-scoped setting read, the Hermes home, and the
tool names more than one guard names. (The hook wrapper is `verdict.safe_hook`.) Imports nothing from Emporia and nothing from the rest of the plugin: it is
loaded as a package module or, in tests and by the dashboard, as a bare file.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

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


def yaml_loader():
    """A safe YAML loader, in the order the key guard's config rule reads: ruamel.yaml (the parser Hermes itself uses),
    else PyYAML, else None (the caller treats that as unknown and fails closed)."""
    try:
        from ruamel.yaml import YAML
    except ImportError:
        pass
    else:
        return YAML(typ="safe", pure=True).load
    try:
        import yaml
    except ImportError:
        return None
    return yaml.safe_load


def server_prefix_of(name) -> str:
    """The tool prefix Hermes gives an MCP server of this name (`tools/mcp/schema.py`: every character outside
    [A-Za-z0-9_] becomes `_`), lowercased."""
    return "mcp__" + re.sub(r"[^A-Za-z0-9_]", "_", str(name or "")).lower() + "__"


def takes_own_prefix(name) -> bool:
    """Whether an MCP server of this name would get tools that start with Emporia's prefix: `emporia` itself and any
    lookalike (`emporia-`, `emporia.`, `emporia__fs`, `Emporia`). The key guard keeps a pinned copy
    (`key_guard_hermes._takes_own_prefix`), held equal by a test."""
    return server_prefix_of(name).startswith(TOOL_PREFIX)


_CONFIG_CACHE: dict[str, tuple[tuple, Any]] = {}
_RACY_NS = 2_000_000_000


def profile_config(config: Path | None = None) -> dict | None:
    """The profile's config.yaml as a dict (read with `yaml_loader`, cached on the file's mtime and size), or None when
    it cannot be read: no file, over 1 MB, not a mapping, a parse error, no YAML parser. Read-only; never a `.env`."""
    config = config or home() / "config.yaml"
    try:
        st = config.stat()
        stamp = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        key = str(config)
        hit = _CONFIG_CACHE.get(key)
        # A coarse clock stamps two quick rewrites alike: a file changed in the last 2 s is read again (int-218 S-4).
        if hit and hit[0] == stamp and time.time_ns() - max(st.st_mtime_ns, st.st_ctime_ns) > _RACY_NS:
            return hit[1]
        doc = None
        load = yaml_loader()
        if load is not None and st.st_size <= 1_000_000:
            parsed = load(config.read_text(encoding="utf-8"))
            doc = parsed if isinstance(parsed, dict) else None
        if doc is not None:                          # a failed parse is not kept: the next call reads again
            if len(_CONFIG_CACHE) > 64:
                _CONFIG_CACHE.clear()
            _CONFIG_CACHE[key] = (stamp, doc)
        return doc
    except Exception:  # noqa: BLE001 — anything unreadable: unknown (the callers fail closed)
        return None


def _own_server_alone(config: Path) -> bool:
    """True when the profile's `mcp_servers` holds exactly one server that takes Emporia's prefix and its key is
    exactly `emporia`. Unreadable, no parser, no `mcp_servers`: False."""
    doc = profile_config(config)
    servers = doc.get("mcp_servers") if isinstance(doc, dict) else None
    return isinstance(servers, dict) and [k for k in servers if takes_own_prefix(k)] == ["emporia"]


def is_own_tool(name) -> bool:
    """Whether a tool name is Emporia's own MCP server's tool. The prefix alone is not enough: Hermes sanitizes a
    server's name, so another server (`emporia-`, `emporia__fs`) gets the same prefix. It counts only when this
    profile's config.yaml configures exactly one server with that prefix and it is the one named `emporia`; any
    collision, no config, or no YAML parser means no tool is Emporia's (fail closed). MCP servers that plugins ship
    (not in config.yaml; `hermes_cli.plugins.get_portable_mcp_server_names_nowait`, read, never written) count in
    the collision check too. A Hermes without that call leaves the config check alone; a call that raises is a collision (no
    tool is Emporia's until it answers)."""
    return (isinstance(name, str) and name.startswith(TOOL_PREFIX) and _own_server_alone(home() / "config.yaml")
            and not _plugin_server_collides())


def _plugin_server_collides() -> bool:
    """Whether a plugin ships an MCP server that takes Emporia's prefix. Emporia's own server lives in config.yaml
    (`hermes emporia setup`), so a plugin-shipped one with that prefix is somebody else's."""
    try:
        from hermes_cli.plugins import get_portable_mcp_server_names_nowait
    except ImportError:                # no Hermes module, or one without this call (before 0.23): the config check stands alone
        return False
    try:
        names = get_portable_mcp_server_names_nowait()
        return any(takes_own_prefix(n) for n in names)
    except Exception:  # noqa: BLE001 — the call exists and failed: nobody can say who ships a server, so none is Emporia's
        return True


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

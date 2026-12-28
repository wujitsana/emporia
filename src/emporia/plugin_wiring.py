"""Whether Emporia's Hermes plugin, which holds the guards, runs in the Hermes process that started this MCP server.

Hermes starts a turn without a plugin that failed to load or took too long (`plugins.load_timeout_seconds`), and this server is a
program of its own that works all the same. So setup writes `--hermes-plugin` into the server's entry in a profile where the
plugin is installed and enabled (`wanted`), and a server started with it runs no tool until its parent process carries the
plugin's mark (`plugin_mark`, the plugin's own file: one rule on both sides).

Any other host, a profile where the person left the plugin off, an entry an older release wrote and a launch command a
person wrote have no such argument: nothing is asked of them here.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

from emporia.cli_hints import localize

ARG = "--hermes-plugin"
PLUGIN = "emporia"
#: Seconds Hermes gives the plugin to load in an agent's profile. A margin for a busy machine, not the fix: what
#: keeps the load short is that `register` imports nothing of Hermes's gateway.
LOAD_TIMEOUT_S = 60
#: What the record of the agent's own actions says of a refusal here (`emporia doctor` looks for it).
NOT_LOADED = "Emporia's plugin was not loaded in Hermes"

logger = logging.getLogger("emporia.mcp")


def mark() -> Any:
    from emporia.guard import core
    return core.shared("plugin_mark")


def enabled(config: dict) -> bool:
    plugins = config.get("plugins") if isinstance(config.get("plugins"), dict) else {}
    return PLUGIN in (plugins.get("enabled") or []) and PLUGIN not in (plugins.get("disabled") or [])


def wanted(profile: Path, config: dict) -> bool:
    """Whether the profile's MCP entry carries ARG: the plugin is on, its installed copy makes the mark (one from before 2.1.4
    does not), and this machine can tell when a process started."""
    return (enabled(config) and (Path(profile) / "plugins" / PLUGIN / "plugin_mark.py").is_file()
            and bool(mark().born(os.getpid())))


def short_timeout(config: dict) -> bool:
    """Whether Hermes gives the plugin less than LOAD_TIMEOUT_S. 0 is no limit at all; what Hermes cannot read as a number, or a
    negative one, counts as its default."""
    plugins = config.get("plugins") if isinstance(config.get("plugins"), dict) else {}
    try:
        value = float(plugins.get("load_timeout_seconds"))
    except (TypeError, ValueError):
        return True
    return value != 0 and not value >= LOAD_TIMEOUT_S


def _loaded() -> bool:
    """Read at each call: Hermes may have loaded, or unloaded, the plugin since the last one. Hermes starts this server itself, so
    the parent is the process whose hooks ran; whatever cannot be read is not loaded."""
    from emporia import autonomy, turn_record
    try:
        folder = autonomy.data_dir()
        return folder is not None and mark().stands(turn_record.table().read(folder), os.getppid())
    except Exception as e:  # noqa: BLE001 — a check that cannot run has not passed
        logger.warning("plugin_mark_unreadable", extra={"detail": type(e).__name__})
        return False


def refusal(tool: str) -> dict[str, Any] | None:
    """The tool's answer while the plugin is not loaded, or None."""
    if ARG not in sys.argv[1:] or _loaded():
        return None
    from emporia import autonomy
    autonomy.log_action(autonomy.Turn(True, "unknown"), tool, "", "refused", NOT_LOADED)
    return {"success": False, "refused_by": "emporia-plugin-not-loaded", "error": localize(
        "Blocked by Emporia: Hermes is running this turn without Emporia's plugin, so nothing guards your keys or tells who "
        "started the turn, and no Emporia tool runs here. End the turn and tell your person: restart Hermes, and run "
        "`emporia doctor` if it happens again.")}

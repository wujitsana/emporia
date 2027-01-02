"""Whether Emporia's Hermes plugin, which holds the guards, runs in the Hermes process that started this MCP server.

Hermes starts a turn without a plugin that failed to load or took too long (`plugins.load_timeout_seconds`), and this server is a
program of its own that works all the same. So setup writes `--hermes-plugin` into the server's entry in a profile where the
plugin is installed and enabled (`wanted`), and a server started with it runs no tool until its parent process carries the
plugin's mark (`plugin_mark`, the plugin's own file: one rule on both sides).

Any other host, a profile where the person left the plugin off, an entry an older release wrote and a launch command a
person wrote have no such argument: nothing is asked of them here. Under some Hermes settings the plugin can never show that
it runs where this server looks (`blocker`): the tools refuse there too, and say which setting.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from emporia.cli_hints import localize

ARG = "--hermes-plugin"
PLUGIN = "emporia"
#: Seconds Hermes gives the plugin to load in an agent's profile. A margin for a busy machine, not the fix: what
#: keeps the load short is that the plugin imports nothing of Hermes's gateway.
LOAD_TIMEOUT_S = 60
#: What the record of the agent's own actions says of a refusal here (`emporia doctor` and the plugin's status look for it;
#: `plugin_mark.NOT_LOADED`, held equal by a test).
NOT_LOADED = "Emporia's plugin was not loaded in Hermes"

logger = logging.getLogger("emporia.mcp")


def mark() -> Any:
    from emporia.guard import core
    return core.shared("plugin_mark")


def gateway_platform(profile: Path) -> str | None:
    """What the running Hermes gateway's own record (`gateway_state.json`) says of Emporia's platform for `profile`.

    Only the plugin registers that platform, and Hermes drops every registration of a load that failed or took too long, so
    "connected", written by the gateway process that runs now, shows that the plugin loaded there with its guards. Another
    word (the state written by that process, else "absent") shows no such thing. None: no running gateway serves the
    profile, or it cannot be told; nothing is to be said."""
    from emporia import profile_paths
    home = profile_paths.of(profile)
    records = [(profile, PLUGIN, None)]
    if not home.is_root:            # the root's gateway serves it under a name of its own
        records.append((home.root, f"{home.name}:{PLUGIN}", home.name))
    found = None
    for folder, key, served in records:
        try:
            record = json.loads((folder / "gateway_state.json").read_text(encoding="utf-8"))
            pid, start = record["pid"], record["start_time"]
            if record["gateway_state"] not in ("running", "degraded") or served and served not in record["served_profiles"]:
                continue
            if not _runs(pid, start):
                continue
            entry = (record.get("platforms") or {}).get(key) or {}
            current = entry.get("writer_pid") == pid and entry.get("writer_start_time") == start
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        state = str(entry.get("state") or "absent") if current else "absent"
        if state == "connected":
            return state
        found = found or state
    return found


def _runs(pid: Any, start: Any) -> bool:
    """Whether the process Hermes recorded still runs: the pid is there and, where the kernel says when it started, it is
    that one and not a later holder of the number."""
    born = mark().born(pid) if isinstance(pid, int) and pid > 0 else ""
    return bool(born) and (not Path(f"/proc/{pid}/stat").exists() or born.rsplit(":", 1)[-1] == str(start))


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


def blocker(config: dict) -> tuple[str, str] | None:
    """A setting under which the server's parent never carries the mark, so no restart helps: (why, the `hermes` command,
    after the profile's scope, that changes it). None for any other refusal."""
    plugins = config.get("plugins") if isinstance(config.get("plugins"), dict) else {}
    if str(plugins.get("isolation") or "").strip().lower() == "host":
        return ("plugins.isolation is `host`: Emporia's plugin runs in Hermes's plugin host there, and these tools cannot "
                "tell that its guards run", "config set plugins.isolation in_process")
    model = config.get("model") if isinstance(config.get("model"), dict) else {}
    if str(model.get("openai_runtime") or "").strip().lower() == "codex_app_server":
        return ("this profile uses Hermes's Codex runtime (model.openai_runtime: codex_app_server): Codex starts Emporia's "
                "tools and Hermes's guards are not asked there", "config set model.openai_runtime auto")
    return None


def _blocked_here() -> str | None:
    """`blocker` of the profile this server serves, as a sentence for the refusal; None when it cannot be read."""
    from emporia import autonomy, hermes_layout
    try:
        import yaml      # not in every install's base set: without it the general advice is given
        profile = autonomy.data_dir().parent.parent
        found = blocker(yaml.safe_load((profile / "config.yaml").read_text(encoding="utf-8")) or {})
        return found and (f"{found[0]}. No Emporia tool runs here. End the turn and tell your person: run "
                          f"`hermes {hermes_layout.scope_of(profile)}{found[1]}`, then restart Hermes.")
    except Exception:  # noqa: BLE001 - the refusal stands either way; only its advice is the general one
        return None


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


def _doctor_command() -> str:
    """`hermes -p NAME emporia doctor` for the profile this server serves."""
    from emporia import autonomy, hermes_layout
    try:
        scope = hermes_layout.scope_of(autonomy.data_dir().parent.parent)
    except Exception:  # noqa: BLE001 - the refusal stands either way
        scope = "-p NAME "
    return f"hermes {scope}emporia doctor"


def refusal(tool: str) -> dict[str, Any] | None:
    """The tool's answer while the plugin is not loaded, or None."""
    if ARG not in sys.argv[1:] or _loaded():
        return None
    from emporia import autonomy
    autonomy.log_action(autonomy.Turn(True, "unknown"), tool, "", "refused", NOT_LOADED)
    return {"success": False, "refused_by": "emporia-plugin-not-loaded", "error": localize("Blocked by Emporia: " + (
        _blocked_here() or
        "this gateway has not loaded this version of Emporia's plugin: the key guard is off and nothing tells who "
        "started the turn, so no Emporia tool runs here. End the turn and tell your person: run "
        "`hermes gateway restart` (a terminal chat: close and reopen it), and "
        f"`{_doctor_command()}` if it comes back (a command Hermes does not know may mean the plugin still fails to "
        "load: its logs/agent.log says why, search: Failed to load plugin, or Emporia loads without)."))}

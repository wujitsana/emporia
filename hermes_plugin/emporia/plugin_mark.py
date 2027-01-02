"""The mark that says "Emporia's plugin is loaded in THIS Hermes process", which Emporia's MCP server asks for.

Hermes goes on without a plugin whose load failed or took too long, while the MCP server is a program of its own and works:
the agent then has every Emporia tool and none of the guards. So the plugin leaves a mark in the profile's turn table
(`autonomy.json`, key `loaded`), and the server, where setup told it that the plugin belongs here (`emporia.plugin_wiring`),
refuses while the process that started it has none.

* **Made by a hook that runs, never by the load.** Hermes tells a plugin nothing when it gives up on its load, and the load
  goes on in a thread nobody waits for. A `pre_tool_call` that Hermes calls is the proof: Hermes asks it before every tool
  call that will run (a chat, a relay turn, a scheduled run, a delegated child), waits for it, and it is the last one the
  plugin declares. A call refused before it was asked leaves no mark, and runs no tool that would ask for one.
* **Bound to one process**: the pid and the moment that process started (`born`), so a mark an earlier run left, or a pid
  used again, does not count. Two processes of one profile each have their own.
* **Taken back** when Hermes unloads the plugin (`withdraw`).

Standard library only: the runtime loads this file by path (`emporia.guard.core.shared`), so both sides read one rule.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import subprocess
import threading
from pathlib import Path
from typing import Any

KEY = "loaded"
#: What the log of the agent's own actions says of a tool refused because no mark was there.
NOT_LOADED = "Emporia's plugin was not loaded in Hermes"


def born(pid: int) -> str:
    """The moment the process `pid` started, in words that no other process of that pid shares: the boot and the kernel's
    clock ticks since (Linux), else what `ps` says. "" when it cannot be told, which never counts as loaded."""
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        stat = Path(f"/proc/{pid}/stat").read_text(errors="replace")
        return f"{boot}:{stat.rpartition(')')[2].split()[19]}"          # field 22, counted after the program's name
    except (OSError, IndexError):
        pass
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5,
                             stdin=subprocess.DEVNULL, env={"PATH": os.defpath, "LC_ALL": "C", "TZ": "UTC"})
    except (OSError, subprocess.SubprocessError):
        return ""
    return " ".join(out.stdout.split()) if out.returncode == 0 else ""


def _marks(data: dict) -> dict:
    marks = data.get(KEY)
    return marks if isinstance(marks, dict) else {}


def stands(data: dict, pid: int) -> bool:
    """Whether the table holds a mark of the process that has this pid now."""
    entry = _marks(data).get(str(pid))
    now = born(pid)
    return bool(now) and isinstance(entry, dict) and entry.get("born") == now


class Mark:
    """One load of the plugin. `turns` is `relay_turn`: the folder of the profile a call is for, and the table's one writer."""

    def __init__(self, turns: Any) -> None:
        self._turns, self._load = turns, secrets.token_hex(8)
        self._folders: set[Path] = set()
        self._lock, self._gone = threading.Lock(), False

    def pre_tool_call(self, tool_name: str = "", **_ignored: Any) -> None:
        """Before an Emporia tool: the mark is there. Read each time (another process, or a damaged table, may have dropped
        it), written only when it is missing. The pid is this call's own, so a forked worker marks itself."""
        if not str(tool_name or "").startswith(self._turns.TOOL_PREFIX):
            return
        pid, folder = os.getpid(), self._turns.data_dir()
        mine = {"born": born(pid), "load": self._load}
        with self._lock:                 # a call still running while Hermes unloads the plugin must not mark after `withdraw`
            if self._gone or _marks(self._turns.turn_table.read(folder)).get(str(pid)) == mine:
                return

            def put(data: dict) -> None:
                kept = {k: v for k, v in _marks(data).items() if k.isdigit() and stands(data, int(k))}
                data[KEY] = {**kept, str(pid): mine}
            self._turns._locked_update(put)
            self._folders.add(folder)

    def withdraw(self) -> None:
        """Hermes unloads this load of the plugin: its marks go, a newer load's stay."""
        def drop(data: dict) -> None:
            data[KEY] = {k: v for k, v in _marks(data).items() if not (isinstance(v, dict) and v.get("load") == self._load)}
        with self._lock:
            self._gone = True
            for folder in self._folders:
                with contextlib.suppress(OSError):         # a profile that is gone has no mark, and stops no other's
                    self._turns.turn_table.update(folder, drop, create=False)

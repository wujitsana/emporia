"""The console a profile's dashboard started, recorded next to its socket, so a later load of the dashboard module can
stop it (Hermes 1.0.3 re-imports an updated plugin's dashboard module, and the fresh module's table of consoles starts
empty: without this the first console kept running beside the new one, and on exit removed the socket the new one uses).

Only a console that is this process's own child is stopped: an earlier load of the dashboard module in this same
process started it. A child's process id stays its own until this process reads its exit, so it cannot have been given
to something else; and another dashboard process's console (not our child) is never touched. No process is looked up by
name or read from the process table.

Imports nothing from Emporia (the dashboard loads it by path, like `_common`).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from pathlib import Path

log = logging.getLogger("emporia.dashboard_plugin")

#: Next to the console's socket: the process id of the console this dashboard last started, and the socket it serves.
PID_NAME = "console.pid"


def own_child_running(pid: int) -> bool | None:
    """True while `pid` is a running child of this process; False once that child has exited (its exit is read here,
    so a `Popen` of an earlier module load later reads it as ended); None when it is not this process's child, or this
    system cannot say (no `waitpid` with `WNOHANG`: the console needs a Unix socket, so never in practice)."""
    if pid <= 1 or pid == os.getpid() or not hasattr(os, "WNOHANG"):
        return None
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return None
    except OSError:
        return None
    return done != pid


def _wait_exit(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while own_child_running(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def record(runtime: Path, pid: int, sock: Path) -> None:
    try:
        path = runtime / PID_NAME
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"pid": pid, "socket": str(sock)}, f)
    except OSError:
        log.warning("Emporia: could not record the console's process id in %s", runtime)


def stop_recorded(runtime: Path, sock: Path) -> None:
    """Stop the console an earlier load of the dashboard in this process started for `sock`, whether it is serving yet
    or still starting, and wait for it to exit (its server removes the socket path while it shuts down, and the new
    console is about to bind that path). The record is removed once that console is stopped or already gone; a record
    of a console that is not this process's child is left as it is. Never raises."""
    path = runtime / PID_NAME
    try:
        recorded = json.loads(path.read_text())
        pid = int(recorded["pid"])
        if recorded.get("socket") != str(sock):
            return
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    try:
        running = own_child_running(pid)
        if running is None:
            return
        if running:
            os.kill(pid, signal.SIGTERM)
            if not _wait_exit(pid, 5):
                os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
                if not _wait_exit(pid, 2):
                    return
            log.info("Emporia: stopped the console an earlier load of the dashboard started (pid %s)", pid)
        path.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass

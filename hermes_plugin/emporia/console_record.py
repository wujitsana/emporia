"""The console a profile's dashboard started, recorded next to its socket, so a later load of the dashboard module can
stop it (Hermes 1.0.3 re-imports an updated plugin's dashboard module, and the fresh module's table of consoles starts
empty: without this the first console kept running beside the new one, and on exit removed the socket the new one uses).

A recorded process is stopped only while it is the one serving this profile's console socket, as the system reports
the peer of a connection to it: a process id the system has since given to something else is never touched, and no
process is looked up by name or read from the process table.

Imports nothing from Emporia (the dashboard loads it by path, like `_common`).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import struct
import sys
import time
from pathlib import Path

log = logging.getLogger("emporia.dashboard_plugin")

#: Next to the console's socket: the process id of the console this dashboard last started, and the socket it serves.
PID_NAME = "console.pid"
_LOCAL_PEERPID = 0x002          # macOS <sys/un.h>: the peer's process id, at level SOL_LOCAL (0)


def serving_pid(sock: Path) -> int | None:
    """The process id serving the Unix socket `sock`, or None when nothing serves it or the system cannot say."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(1.0)
        s.connect(str(sock))
        if hasattr(socket, "SO_PEERCRED"):                                   # Linux: struct ucred {pid, uid, gid}
            pid, _uid, _gid = struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                               struct.calcsize("3i")))
            return pid or None
        if sys.platform == "darwin":
            return struct.unpack("i", s.getsockopt(0, _LOCAL_PEERPID, struct.calcsize("i")))[0] or None
        return None
    except (OSError, struct.error):
        return None
    finally:
        s.close()


def gone(pid: int) -> bool:
    """Whether process `pid` has exited (reaped here when it is this process's own child: an exited child is otherwise
    still listed until its parent reads its status)."""
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)
        return done == pid
    except ChildProcessError:
        pass                                    # not this process's child: ask the system whether it is still there
    except OSError:
        return False
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True
    except OSError:
        return False                            # there, but not ours to signal


def _wait_gone(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not gone(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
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
    """Stop the console a previous load of the dashboard started for `sock`, if it still serves it. Never raises."""
    path = runtime / PID_NAME
    try:
        recorded = json.loads(path.read_text())
        pid = int(recorded["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return
    try:
        if recorded.get("socket") == str(sock) and 1 < pid != os.getpid() and serving_pid(sock) == pid:
            os.kill(pid, signal.SIGTERM)
            # Wait for it to exit, not only to stop answering: its server removes the socket path while it shuts down,
            # and the new console is about to bind that path.
            if not _wait_gone(pid, 5):
                os.kill(pid, signal.SIGKILL)
                _wait_gone(pid, 2)
            log.info("Emporia: stopped the console an earlier load of the dashboard started (pid %s)", pid)
        path.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass

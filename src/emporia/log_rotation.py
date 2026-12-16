"""One bound for the relay's log, local and Docker alike: 10 MB a file, 3 files.

Docker keeps `json-file` with max-size/max-file (relay_host writes them from the constants here). A relay
started with `emporia relay start` has its stdout/stderr on a file the parent opened, and the parent is gone
by the time the file grows, so two parts keep `.relay.log` bounded:

- at start, the parent calls `rotate_at_start(path)`: a log already over the cap is shifted to `.1`
  (`.1` to `.2`, the oldest dropped), `.1` trimmed to its last 10 MB, and a fresh file begins;
- while running, the relay replaces `sys.stdout`/`sys.stderr` with a `RotatingStream` on the path named by
  EMPORIA_RELAY_LOG (`redirect_from_env`, called first in `configure_logging`). Everything Python writes
  (the JSON lines, uvicorn, tracebacks) rotates. What the process writes before that point (an import
  error) goes through the file descriptors the parent handed over, so a crash before logging starts still
  reaches the file.
"""

from __future__ import annotations

import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_FILES = 3                       # the current file and two older
LOG_BACKUPS = LOG_FILES - 1
DOCKER_MAX_SIZE = "10m"             # the same bound, as Docker's json-file option spells it
DOCKER_MAX_FILE = str(LOG_FILES)
ENV_NAME = "EMPORIA_RELAY_LOG"


def older(path: Path) -> list[Path]:
    """The older files that exist, newest first (`.1`, `.2`)."""
    out = [path.with_name(f"{path.name}.{i}") for i in range(1, LOG_BACKUPS + 1)]
    return [p for p in out if p.exists()]


def rotate_at_start(path: Path, max_bytes: int = LOG_MAX_BYTES) -> bool:
    """Shift a log over the cap to `.1` before a relay starts; one under it is left alone. True: rotated."""
    try:
        if path.stat().st_size <= max_bytes:
            return False
    except OSError:
        return False
    names = [path] + [path.with_name(f"{path.name}.{i}") for i in range(1, LOG_BACKUPS + 1)]
    names[-1].unlink(missing_ok=True)
    for i in range(len(names) - 1, 0, -1):
        if names[i - 1].exists():
            os.replace(names[i - 1], names[i])
    first = names[1]
    if first.stat().st_size > max_bytes:          # an old unbounded log: keep its last stretch only
        with first.open("rb") as f:
            f.seek(-max_bytes, os.SEEK_END)
            tail = f.read()
        first.write_bytes(tail)
    return True


class RotatingStream(RotatingFileHandler):
    """A text stream (write/flush/isatty) that rolls its file over at the cap."""

    def __init__(self, path: Path, max_bytes: int = LOG_MAX_BYTES, backups: int = LOG_BACKUPS):
        super().__init__(str(path), mode="a", maxBytes=max_bytes, backupCount=backups, encoding="utf-8",
                         errors="replace")

    def write(self, text: str) -> int:
        self.acquire()
        try:
            if self.stream is None:
                self.stream = self._open()
            if self.stream.tell() + len(text.encode("utf-8", "replace")) > self.maxBytes:
                self.doRollover()
            self.stream.write(text)
            self.stream.flush()
        except OSError:
            pass
        finally:
            self.release()
        return len(text)

    def flush(self) -> None:           # write() already flushes
        pass

    def isatty(self) -> bool:
        return False


def redirect_from_env() -> bool:
    """In the relay: write stdout and stderr through a RotatingStream when EMPORIA_RELAY_LOG names a file."""
    name = os.environ.get(ENV_NAME, "").strip()
    if not name:
        return False
    try:
        stream = RotatingStream(Path(name))
        stream.write("")
    except OSError:
        return False
    sys.stdout = sys.stderr = stream
    return True

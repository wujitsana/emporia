"""One bound for the relay's log, local and Docker alike: a bounded total (default 100 MB: 4 files of 25 MB).

Docker keeps `json-file` with max-size/max-file (relay_host writes them from the constants here). A relay
started with `emporia relay start` has its stdout/stderr on a file the parent opened, and the parent is gone
by the time the file grows, so two parts keep `.relay.log` bounded:

- at start, the parent calls `rotate_at_start(path)`: a log already over the cap is shifted to `.1`
  (`.1` to `.2`, the oldest dropped), `.1` trimmed to one file's cap, and a fresh file begins;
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

MB = 1024 * 1024
LOG_FILES = 4                       # the current file and three older
LOG_BACKUPS = LOG_FILES - 1
DEFAULT_TOTAL_MB = 100              # EMPORIA_RELAY_LOG_MB: all the files together
MIN_TOTAL_MB = 10
CAP_SHARE = 0.05                    # never more than this share of EMPORIA_MAX_DATA_GB (the log is counted in it)
DEFAULT_MAX_DATA_GB = 40
LOG_MAX_BYTES = DEFAULT_TOTAL_MB * MB // LOG_FILES      # a file, at the default total
DOCKER_MAX_SIZE = "10m"             # the small services (cloudflared, Caddy) keep their small caps
DOCKER_MAX_FILE = "3"
ENV_NAME = "EMPORIA_RELAY_LOG"
SIZE_ENV = "EMPORIA_RELAY_LOG_MB"


def clamp_total_mb(raw: str | None, max_data_gb: str | None = None) -> tuple[int, str]:
    """(total MB, a problem to say once or ""). At least 10, at most 5% of EMPORIA_MAX_DATA_GB (0 or a bad cap: the
    default 40 GB, so the log is bounded even with no data cap). A non-number or out-of-range value reads as the clamp."""
    try:
        gb = int(max_data_gb) if max_data_gb not in (None, "") else DEFAULT_MAX_DATA_GB
    except ValueError:
        gb = DEFAULT_MAX_DATA_GB
    if gb <= 0:
        gb = DEFAULT_MAX_DATA_GB
    hi = max(MIN_TOTAL_MB, int(gb * 1024 * CAP_SHARE))
    if raw is None or raw.strip() == "":
        return min(max(DEFAULT_TOTAL_MB, MIN_TOTAL_MB), hi), ""
    try:
        want = int(raw.strip())
    except ValueError:
        got = min(DEFAULT_TOTAL_MB, hi)
        return got, f"{SIZE_ENV}={raw!r} is not a whole number of MB: using {got}"
    got = min(max(want, MIN_TOTAL_MB), hi)
    return got, "" if got == want else f"{SIZE_ENV}={want} is outside {MIN_TOTAL_MB}..{hi} MB: using {got}"


def total_mb(env: os._Environ[str] | dict[str, str] | None = None) -> tuple[int, str]:
    env = os.environ if env is None else env
    return clamp_total_mb(env.get(SIZE_ENV), env.get("EMPORIA_MAX_DATA_GB"))


def file_bytes(total: int | None = None) -> int:
    """One file's cap: the total over LOG_FILES."""
    return (total_mb()[0] if total is None else total) * MB // LOG_FILES


def docker_options(env: dict[str, str] | None = None) -> tuple[str, str]:
    """(max-size, max-file) for the relay service's json-file driver: the same total, from the same home."""
    return f"{max(1, total_mb(env)[0] // LOG_FILES)}m", str(LOG_FILES)


def env_for(folder: Path) -> dict[str, str]:
    """What a Docker relay's compose file is sized from: the two settings in the relay folder's own .env (the file the
    compose env_file names, read through `profile_env`), else this command's environment, else the defaults."""
    from emporia import profile_env
    held = profile_env.read_names(Path(folder) / ".env", [SIZE_ENV, "EMPORIA_MAX_DATA_GB"])
    return {**os.environ, **{k: v for k, v in held.items() if v.strip()}}


def older(path: Path) -> list[Path]:
    """The older files that exist, newest first (`.1`, `.2`)."""
    out = [path.with_name(f"{path.name}.{i}") for i in range(1, LOG_BACKUPS + 1)]
    return [p for p in out if p.exists()]


def rotate_at_start(path: Path, max_bytes: int | None = None) -> bool:
    """Shift a log over the cap to `.1` before a relay starts; one under it is left alone. True: rotated."""
    max_bytes = file_bytes() if max_bytes is None else max_bytes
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

    def __init__(self, path: Path, max_bytes: int | None = None, backups: int = LOG_BACKUPS):
        super().__init__(str(path), mode="a", maxBytes=file_bytes() if max_bytes is None else max_bytes, backupCount=backups, encoding="utf-8",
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
        problem = total_mb()[1]
        if problem:
            stream.write(f"relay log: {problem}\n")
    except OSError:
        return False
    sys.stdout = sys.stderr = stream
    return True

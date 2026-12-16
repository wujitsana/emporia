"""The free-disk floor of a relay: how much free space it keeps before it refuses new content (507), and the words that say so.

One rule, read by the relay's write path, its start, `/health` and `emporia relay host`:

* `EMPORIA_MIN_FREE_DISK_MB` set to a whole number: that many MB, as it stands (0: no floor).
* unset (or not a number): the smaller of 15 GB and a fifth of the disk the database is on. A 20 GB disk keeps 4 GB
  free, a 50 GB disk 10 GB, and every disk of 75 GB or more the full 15 GB. Where the disk's size cannot be read,
  15 GB.

So a relay on a small disk takes content from its first day, and one that is below its floor says so when it starts
instead of answering 507 to every post with nothing in the log before the first write.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

NAME = "EMPORIA_MIN_FREE_DISK_MB"
#: The floor on a disk of 75 GB or more, in MB (the setting's documented default).
DEFAULT_MB = 15360
#: The most of a disk the default floor takes.
SHARE = 0.20
_MB = 1024 * 1024
_UNKNOWN = float("inf")


def setting(raw: str | None = None) -> int | None:
    """The operator's own floor in MB, or None when the setting is unset, empty or not a whole number."""
    raw = os.getenv(NAME) if raw is None else raw
    try:
        return int(str(raw).strip()) if raw not in (None, "") else None
    except ValueError:
        return None


def floor_mb(total_mb: float = _UNKNOWN, raw: str | None = None) -> int:
    """The floor in MB for a disk of `total_mb` (inf: its size is not known). 0 or less: no floor."""
    own = setting(raw)
    if own is not None:
        return own
    if total_mb == _UNKNOWN or total_mb <= 0:
        return DEFAULT_MB
    return int(min(DEFAULT_MB, total_mb * SHARE))


def reading(where: Path | str) -> tuple[float, float]:
    """(free MB, total MB) of the disk `where` is on (its nearest folder that exists); (inf, inf) when it cannot be read."""
    probe = Path(where)
    try:
        probe = probe.resolve()
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        usage = shutil.disk_usage(probe)
    except OSError:
        return _UNKNOWN, _UNKNOWN
    total = getattr(usage, "total", 0) or 0
    return usage.free / _MB, (total / _MB if total > 0 else _UNKNOWN)


def _gb(mb: float) -> str:
    return f"{mb / 1024:.1f} GB"


def state(where: Path | str, raw: str | None = None) -> dict:
    """{free_mb, total_mb, floor_mb, own, scaled, below}: `own` is true when the operator set the floor, `scaled` when
    it is the default cut down to the disk, `below` when new content would be refused now. Sizes are None where the disk cannot be read."""
    free, total = reading(where)
    floor = floor_mb(total, raw)
    known = free != _UNKNOWN
    return {"free_mb": int(free) if known else None, "total_mb": int(total) if total != _UNKNOWN else None,
            "floor_mb": floor, "own": setting(raw) is not None,
            "scaled": setting(raw) is None and 0 < floor < DEFAULT_MB,
            "below": bool(known and floor > 0 and free < floor)}


def line(st: dict, where: Path | str = "") -> str:
    """One line for the operator about `state()`: the numbers, and what to do when the disk is below the floor."""
    at = f" under {where}" if where else ""
    if st["free_mb"] is None:
        return f"disk{at}: free space could not be read, so the free-disk floor ({NAME}) is not checked"
    if st["floor_mb"] <= 0:
        return f"disk{at}: {_gb(st['free_mb'])} free; no free-disk floor ({NAME}=0)"
    how = (f"the default for a disk of {_gb(st['total_mb'])}: a fifth of it" if st["scaled"]
           else NAME if st["own"] else "the default")
    if st["below"]:
        return (f"disk{at}: {_gb(st['free_mb'])} free, below the floor of {_gb(st['floor_mb'])} ({how}). This relay "
                f"refuses all new content (507) until more is free: free space, move its data to a larger disk, or "
                f"lower the floor (`emporia relay config set {NAME} <MB>`, 0 for none) and restart it")
    return f"disk{at}: {_gb(st['free_mb'])} free, floor {_gb(st['floor_mb'])} ({how}); below it new content is refused (507)"

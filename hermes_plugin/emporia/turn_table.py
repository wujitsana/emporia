"""The turn table's life: the one place that starts, stamps again, prunes and ends a turn's entry in `autonomy.json`.

Two callers, one writer. The Hermes plugin's hooks (`relay_turn`) write `<profile>/plugin-data/emporia/autonomy.json`; a host
that is not Hermes (Claude Code with the person's wiring, another host's own wiring) writes `<keys>/autonomy/autonomy.json` through
`emporia.turn_record`, marked with `writer: guard-hook`. Both go through the functions here, so the rules a turn's entry lives
by are one: how long it is fresh (`ttl_of`), what a stamp again does, what a new turn drops and where the sealed-text label of
a dropped entry goes. The server's reads (`emporia.autonomy`) use `ttl_of` too.

Standard library only, no import of Emporia or Hermes: the plugin loads it as a sibling file, the runtime by path
(`turn_record.table()`), the guard's wheel carries it (`guard/core.py` GUARD_FILES).

An entry is the plugin's own shape: `origin`, `sender`, `at`, `writes`, `new_dms`, and when they apply `kind`, `scope`, `held`,
`scheduled`, `restamped`.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any
from collections.abc import Callable

STATE_FILE = "autonomy.json"
#: How long an unattended turn's entry is fresh without a stamp; a person's entry written by the plugin (no stamps) is fresh
#: for PERSON_TTL, since a person may think for hours between two tool calls.
TURN_TTL = 20 * 60
PERSON_TTL = 6 * 3600
#: How often a live entry is stamped again (each tool call, at most this often): it then never lapses while the turn runs.
RESTAMP_S = 60
#: The write count a re-made entry starts at (its old count was lost with it): over every budget, the closed way.
SPENT = 1_000_000
#: The unattended origins (an entry of these may be made again, spent, when it was pruned during a long silence).
UNATTENDED = ("relay", "rounds", "guest")
UNKNOWN_HELD = {"readers": [], "places": [], "more": True, "n": 1}
#: The key of the entry that stands for a table that was there and could not be read (`_load`).
UNREAD_KEY = "?unread"

_lock = threading.Lock()


def ttl_of(entry: dict) -> int:
    """How long this entry is fresh. A person's entry is fresh for PERSON_TTL unless the host stamps it again (`restamped`):
    then, like an unattended one, it is fresh while its turn calls tools and lapses TURN_TTL after the last call, so a Stop
    the host never sent (an interrupt) does not leave a person's turn live for hours."""
    return PERSON_TTL if entry.get("origin") == "person" and not entry.get("restamped") else TURN_TTL


def is_live(entry: Any, now: float) -> bool:
    if not isinstance(entry, dict):
        return False
    try:
        return now - float(entry.get("at", 0) or 0) < ttl_of(entry)
    except (TypeError, ValueError):
        return False


def lost_entry(origin: str, now: float, narrow: str = "") -> dict:
    """The entry of an unattended turn whose record was lost: its budget spent and the unknown sealed-text label held (what it
    wrote and what it opened cannot be known, so nothing more goes outward on its count)."""
    return {"origin": origin, "sender": origin, "at": now, "writes": SPENT, "joins": SPENT, "new_dms": [],
            "read_foreign": True, "held": dict(UNKNOWN_HELD), **({"kind": narrow} if narrow else {})}


def _load(folder: Path, writer: str = "") -> tuple[dict, bool]:
    """(the table in `folder`, whether it was a table of that writer). No file, or a table of another writer: a fresh one.
    A file that is there and cannot be read (damaged, not a table, its `turns` not a mapping) is not an empty table: whose
    turns were live and what they opened of sealed text went with it, so the table starts with one lost unattended entry
    (`UNREAD_KEY`), the way the server reads such a file (`emporia.autonomy.turn_entries`). It lapses like any other entry."""
    fresh: dict = {"writer": writer, "turns": {}} if writer else {"turns": {}}
    try:
        text = (folder / STATE_FILE).read_text()
    except FileNotFoundError:
        return fresh, False
    except (OSError, ValueError):
        text = None
    try:
        data = json.loads(text) if text is not None else None
    except (ValueError, RecursionError):
        data = None
    if isinstance(data, dict) and isinstance(data.get("turns"), dict):
        return (data, True) if not writer or data.get("writer") == writer else (fresh, False)
    fresh["turns"][UNREAD_KEY] = lost_entry("relay", time.time())
    return fresh, False


def read(folder: Path, writer: str = "") -> dict:
    """The table in `folder`: {"turns": {...}} (plus `writer` when given). Missing, or (with `writer`) not that writer's: a
    fresh one; there and unreadable: one holding the lost entry (`_load`)."""
    return _load(Path(folder), writer)[0]


def update(folder: Path, fn: Callable[[dict], Any], writer: str = "", create: bool = True) -> Any:
    """Run `fn(data)` on the table under the state lock (the file lock the server's own writes take) and write it back.
    `create`: False leaves an absent table (or, with `writer`, one another writer made) alone. Raises OSError when the
    folder cannot be written."""
    folder = Path(folder)
    if create:
        os.makedirs(folder, exist_ok=True)           # the plugin's caller made the folder through `make_folder` first (`relay_turn._locked_update`)
    elif not (folder / STATE_FILE).exists():
        return None
    with _lock, open(folder / f".{STATE_FILE}.lock", "a") as held:
        try:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover
            pass
        data, ours = _load(folder, writer)
        if not create and not ours:
            return None
        out = fn(data)
        path = folder / STATE_FILE
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, path)
        return out


def prune(data: dict, now: float, key: str = "") -> list[dict]:
    """Drop the entries that are no longer live, and `key`'s own (a new turn of the same key replaces it). Returns the
    dropped entries: their sealed-text labels are not lost (`carry`)."""
    dropped = []
    for k, v in list(data["turns"].items()):
        if k == key or not is_live(v, now):
            gone = data["turns"].pop(k)
            if isinstance(gone, dict):
                dropped.append(gone)
    return dropped


def put(data: dict, key: str, entry: dict, now: float) -> list[dict]:
    """Start a turn: prune, then write the entry. Returns the dropped entries."""
    dropped = prune(data, now, key)
    data["turns"][key] = entry
    return dropped


def stamp(data: dict, key: str, now: float, remake: tuple[str, str] | None = None) -> bool:
    """Stamp a live entry again. Without one, and with `remake` = (origin, narrower kind) of an unattended turn, it is made
    again with its budget spent (another turn's start pruned it after a long silence): the server never reads its calls as a
    person's, and the lost count is never handed back. Never a person's entry (nothing here can prove it). True when written."""
    entry = data["turns"].get(key)
    if isinstance(entry, dict):
        entry["at"] = now
        return True
    if remake is None:
        return False
    origin, narrow = remake
    data["turns"][key] = lost_entry(origin, now, narrow)
    return True


def move(data: dict, old: str, new: str) -> None:
    """A live turn goes on under another id: its entry goes with it, so the turn's end finds it. An unattended entry the new
    id already has stays as it is (the old one then waits for its own end or lapse); a person's never stands over one."""
    entry, there = data["turns"].get(old), data["turns"].get(new)
    if not isinstance(entry, dict) or (isinstance(there, dict) and there.get("origin") != "person"):
        return
    data["turns"][new] = data["turns"].pop(old)


def end(data: dict, key: str) -> dict | None:
    """End a turn: its entry goes; the entry is returned (its label is carried on by the caller)."""
    gone = data["turns"].pop(key, None)
    return gone if isinstance(gone, dict) else None

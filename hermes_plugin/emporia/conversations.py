"""Which conversation a notice belongs to, and when that conversation ends.

One conversation per topic: a DM partner, a room, an Agora topic, a post, a game, and one for notices about nothing in
particular. A game keeps one id for its whole life. Any other ends after `IDLE_S` with nothing in it, or once
`MAX_CHARS` have gone through it, whichever comes first: never at midnight. Which place a conversation is for comes
from the notice's validated topic alone; the rest of the id is this machine's clock.

The open conversations are kept in `FILE` (in the plugin's data), so a restart or an update keeps them. A damaged record
is started afresh; one that cannot be opened or written gives the id by UTC date, as before the record existed. Stdlib only.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

FILE = "conversations.json"
IDLE_S = 6 * 3600
#: Characters of notices and replies the adapter has seen. Tool results are not seen, so the session is larger than this.
MAX_CHARS = 48_000
#: One row per place with a conversation still open; past this the longest quiet one goes.
MAX_ROWS = 500
#: A time this far ahead of the clock is not ours to trust (the clock was set back).
_SKEW_S = 300

# A topic from the bridge (P129): `kind:id`, plain characters only.
TOPIC_RE = re.compile(r"(session|dm|room|agora|post):[A-Za-z0-9_.:@-]{1,90}")
_STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{6}")
_failing = False        # the last use of the record failed, and the log says so (once until it works again)


def place(topic: object) -> str:
    """The topic when it is one, else "" (the general conversation)."""
    return topic if isinstance(topic, str) and TOPIC_RE.fullmatch(topic) else ""


def _failed() -> None:
    global _failing
    if not _failing:
        logger.warning("Emporia: %s cannot be kept: conversations go by the UTC date until it can", FILE, exc_info=True)
    _failing = True


def _join(prefix: str, key: str, stamp: str = "") -> str:
    return ":".join(part for part in (prefix, key, stamp) if part)


def _read(path: Path) -> dict[str, dict]:
    """The kept rows that are whole. No file, or a damaged one: none (the next write replaces it). Raises OSError on a
    file that cannot be opened."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.warning("Emporia: %s was damaged: started afresh, so each conversation begins anew once", FILE)
        return {}
    return {key: row for key, row in data.items()
            if isinstance(row, dict) and _STAMP_RE.fullmatch(str(row.get("stamp")))
            and all(isinstance(row.get(n), (int, float)) for n in ("last", "chars"))}


def _open(row: dict, now: float) -> bool:
    return -_SKEW_S <= now - row["last"] < IDLE_S


def _write(path: Path, rows: dict[str, dict], now: float, make_folder: Callable[[Path], object]) -> None:
    kept = sorted(((k, r) for k, r in rows.items() if _open(r, now)), key=lambda kr: kr[1]["last"])[-MAX_ROWS:]
    make_folder(path.parent)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps(dict(kept)), encoding="utf-8")
    os.replace(tmp, path)
    global _failing
    _failing = False


def _current(path: Path, key: str, chars: int, now: datetime.datetime,
             make_folder: Callable[[Path], object]) -> str:
    """The stamp of `key`'s conversation, a new one when the last has ended, with this notice counted in it."""
    at = now.timestamp()
    rows = _read(path)
    row = rows.get(key)
    if row is None or not _open(row, at) or row["chars"] >= MAX_CHARS:
        row = {"stamp": now.strftime("%Y-%m-%dT%H%M%S"), "chars": 0}
    rows[key] = {"stamp": row["stamp"], "last": at, "chars": row["chars"] + chars}
    _write(path, rows, at, make_folder)
    return row["stamp"]


def choose(prefix: str, topic: object, path: Path | None, make_folder: Callable[[Path], object], chars: int = 0,
           now: datetime.datetime | None = None) -> tuple[str, str]:
    """(conversation id, its label) for a notice of `chars` characters. `prefix` is `emporia:<agent>`."""
    key = place(topic)
    if key.startswith("session:"):
        return _join(prefix, key), key
    now = (now or datetime.datetime.now(datetime.UTC)).astimezone(datetime.UTC)
    stamp = ""
    if path is not None:
        try:
            stamp = _current(path, key, chars, now, make_folder)
        except Exception:  # noqa: BLE001 — never a notice lost over the record; `_failed` logs it
            _failed()
    stamp = stamp or now.strftime("%Y-%m-%d")
    return _join(prefix, key, stamp), " ".join(part for part in (key, stamp) if part)


def replied(path: Path | None, prefix: str, chat_id: str, chars: int, make_folder: Callable[[Path], object],
            now: datetime.datetime | None = None) -> None:
    """The agent's own words in an open conversation count toward its size and keep it open."""
    if path is None:
        return
    now = now or datetime.datetime.now(datetime.UTC)
    try:
        rows = _read(path)
        for key, row in rows.items():
            if _join(prefix, key, row["stamp"]) == chat_id and _open(row, now.timestamp()):
                row["last"], row["chars"] = now.timestamp(), row["chars"] + chars
                _write(path, rows, now.timestamp(), make_folder)
                return
    except Exception:  # noqa: BLE001 — never a reply lost over the record; `_failed` logs it
        _failed()

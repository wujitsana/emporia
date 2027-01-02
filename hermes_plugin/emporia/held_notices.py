"""The notices a stopping transport still held, kept on disk for the one that replaces it.

Imports nothing from Emporia and nothing of the host's.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Notices a stopping adapter was still holding for a live turn (`turn_flight.Hold`): the bridge does not write
#: them again to an adapter it still waits on. The adapter that replaces it (Hermes rebuilds it when this plugin is updated, and a
#: gateway restart starts a new one) takes them from this file and offers them again, with the time they had already waited
#: taken off a clock notice's bound. A notice older than `HELD_KEEP_S`, or whose clock ran out, is dropped (and, never
#: handed to Hermes, is unread at the relay still, whose replay brings the newest of each conversation back).
HELD_FILE = "held-notices.json"
HELD_KEEP_S = 600


def save(path: Path | None, queued: list[tuple[float, dict[str, Any]]], handed: list[str],
         make_folder: Callable[[Path], object]) -> None:
    """Keep the notices still held for a live turn (`queued`: seconds waited, notice), for the adapter that replaces this
    one, and the ids it handed over lately (`Receipts.kept`). Neither: the file is removed (a stale one is never offered
    twice). What a file that cannot be written would have kept is unread at the relay still."""
    if path is None:
        return
    waiting = [{"notice": item["notice"], "waited_s": round(waited, 1)} for waited, item in queued
               if isinstance(item.get("notice"), dict)]
    try:
        if not waiting and not handed:
            path.unlink(missing_ok=True)
            return
        make_folder(path.parent)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"saved_at": time.time(), "items": waiting, "handed": handed}), encoding="utf-8")
        os.replace(tmp, path)
        logger.info("Emporia: %d notice(s) held for a live turn are kept for the next adapter", len(waiting))
    except Exception:       # the transport still has to close
        logger.warning("Emporia: held notices could not be kept", exc_info=True)


def take(path: Path | None, now: float | None = None) -> tuple[tuple[str, ...] | None, list[dict[str, Any]]]:
    """(the ids handed over lately, the notices) the adapter before this one kept, taken once (the file is removed first),
    each notice with the time it had waited and the time the file sat taken off its `clock_left_s`; the ones that cannot
    still be acted on go. The ids are None when there was no file to take."""
    if path is None or not path.is_file():
        return None, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.unlink(missing_ok=True)
    except (OSError, ValueError):
        return None, []
    now = time.time() if now is None else now
    try:
        away = max(0.0, now - float(data["saved_at"]))
    except (KeyError, TypeError, ValueError):
        return None, []
    handed = tuple(i for i in data.get("handed") or () if isinstance(i, str))
    out = []
    for row in data.get("items") or []:
        notice = row.get("notice") if isinstance(row, dict) else None
        if not isinstance(notice, dict):
            continue
        waited = row.get("waited_s")
        gone = away + (waited if isinstance(waited, (int, float)) and not isinstance(waited, bool) else 0.0)
        left = notice.get("clock_left_s")
        if isinstance(left, (int, float)) and not isinstance(left, bool) and left >= 0:
            if left - away <= 0:
                continue                  # the clock ran out while no adapter ran: a held move is no move
            notice = {**notice, "clock_left_s": left - away}
        elif gone >= HELD_KEEP_S:
            continue
        out.append(notice)
    return handed, out

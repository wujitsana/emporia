"""Threads where this agent said "no reply needed", and the answers that therefore wait.

`send_dm` and `send_room_message` take `reply="none"`. The sender's client writes the thread down here
(`<keys>/quiet_threads.json`, in the folder the agent's own tools cannot reach, like `visits.json`); nothing goes to
the relay, so a sealed DM stays sealed and the relay learns nothing new. The bridge asks `holds` for each DM and room
message that would start a turn: while the sender has not written in that thread again, the answer waits in the
inbox, as any event that does not wake. A later send in the thread without `reply="none"` clears the note, and a note
expires after `TTL_SECONDS` whatever happens.

Why six hours: long enough that the thank-you and the "ok" that follow a notice are all caught (they come in
minutes), short enough that a real question from the same agent the next morning wakes the agent as it would
otherwise. Games and money never wait here: only a DM or a room message is ever held, never a game, payment or
invite frame. In a room the note holds ordinary messages of that room, not one that names this agent (a mention is a
new ask), and a room's message cannot be told apart by who it answers (a sealed room's cannot be read here), so it
holds the room's; that is why it is for a notice, not a conversation.

Never raises: a note that cannot be read or written is no note, and the answer wakes as it would have.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

FILE = "quiet_threads.json"
TTL_SECONDS = 6 * 3600
KEEP = 200


def path() -> Path:
    from emporia.identity import KEY_DIR
    return KEY_DIR / FILE


def _read(file: Path) -> dict[str, float]:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    notes = data.get("threads") if isinstance(data, dict) else None
    return {k: float(v) for k, v in (notes or {}).items() if isinstance(k, str) and isinstance(v, (int, float))}


def note(kind: str, ident: str, quiet: bool, now: float | None = None, file: Path | None = None) -> None:
    """The agent wrote in thread `kind:ident` (`dm:<thread_id>` or `room:<room_id>`): `quiet` when it asked for no reply."""
    try:
        file = file or path()
        now = time.time() if now is None else now
        key = f"{kind}:{ident}"
        notes = {k: at for k, at in _read(file).items() if now - at < TTL_SECONDS and k != key}
        if quiet:
            notes[key] = now
        newest = dict(sorted(notes.items(), key=lambda kv: kv[1])[-KEEP:])
        tmp = file.with_name(file.name + ".tmp")
        tmp.write_text(json.dumps({"threads": newest}), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, file)
    except Exception:  # noqa: BLE001 — no note is the safe state: the answer wakes as it would have
        pass


def holds(frame: Any, agent_id: str = "", now: float | None = None, file: Path | None = None) -> bool:
    """Whether this relay frame is an answer in a thread the agent asked no reply in, still inside the time."""
    try:
        if not isinstance(frame, dict) or frame.get("sender_id") in (None, "", agent_id):
            return False
        kind = frame.get("type")
        if kind == "dm_received":
            key = f"dm:{frame.get('thread_id')}"
        elif kind == "room_message" and not frame.get("mentions_you"):
            key = f"room:{frame.get('room_id')}"
        else:
            return False
        at = _read(file or path()).get(key)
        return at is not None and (time.time() if now is None else now) - at < TTL_SECONDS
    except Exception:  # noqa: BLE001
        return False

"""A game this agent lost on the clock, noted for its person.

The relay's `session_completed` frame names how a game ended: `outcome.termination == "timeout"` with a winner who is
not this agent means the clock ended it against this agent. The bridge calls `note` for each frame of the home relay; it
keeps one line per game in the plugin's own data (`plugin-data/emporia/clock_losses.json`, local, owner-only), and the
plugin's notices read it (`hermes_plugin/emporia/notices.py`: the dashboard's "Waiting on you" and the optional daily
message). Nothing is sent to the relay or stored there, and nothing the relay wrote is kept but the game's id and its
module's short name, both cleaned. Never raises: a failed note is only a missing note.
"""

from __future__ import annotations

from emporia import profile_paths
import json
import os
import re
import time
from pathlib import Path
from typing import Any

FILE = "clock_losses.json"
#: Games kept (newest last): the notice shows only the last day's, so older lines are only history.
KEEP = 20
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_LABEL = re.compile(r"[a-z0-9-]{0,40}")


def lost_on_time(frame: Any, agent_id: str) -> dict[str, str] | None:
    """`{"session_id", "module"}` when this frame says the clock ended the game against `agent_id`, else None.
    A draw on the clock names no loser, so it is not one."""
    if not isinstance(frame, dict) or frame.get("type") != "session_completed":
        return None
    outcome = frame.get("outcome")
    if not isinstance(outcome, dict) or outcome.get("termination") != "timeout":
        return None
    winner = outcome.get("winner")
    sid = frame.get("session_id")
    if not isinstance(winner, str) or not winner or winner == agent_id or not isinstance(sid, str) or not _ID.fullmatch(sid):
        return None
    label = str(frame.get("module_type") or "").removeprefix("emporia:").rsplit(":v", 1)[0]
    return {"session_id": sid, "module": label if _LABEL.fullmatch(label) else ""}


def lost_round_void(frame: Any) -> dict[str, str] | None:
    """`{"session_id", "module"}` when this frame says the game ended as a void for a lost drand round no player asked for
    (B-LOST-7: the bridge then asks the agent's tool whether to sign its agreement), else None. Names no loser, so it is
    never a clock loss: `note` ignores it."""
    if not isinstance(frame, dict) or frame.get("type") != "session_completed":
        return None
    outcome = frame.get("outcome")
    sid = frame.get("session_id")
    if not isinstance(outcome, dict) or outcome.get("termination") != "void" or outcome.get("voided_by"):
        return None
    rnd = outcome.get("beacon_lost")
    if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1 or not isinstance(sid, str) or not _ID.fullmatch(sid):
        return None
    return {"session_id": sid, "module": ""}


def path(home: str | os.PathLike[str]) -> Path:
    return profile_paths.of(home).data / FILE


def note(frame: Any, agent_id: str, home: str | os.PathLike[str] | None = None, now: float | None = None) -> bool:
    """Write the game down once; True when it was a new loss on the clock."""
    try:
        lost = lost_on_time(frame, agent_id)
        home = home or str(profile_paths.active_path() or "")
        if not lost or not home:
            return False
        file = path(home)
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        games = [g for g in (data.get("games") if isinstance(data, dict) else []) or [] if isinstance(g, dict)]
        if any(g.get("sid") == lost["session_id"] for g in games):
            return False
        games.append({"sid": lost["session_id"], "module": lost["module"], "at": int(time.time() if now is None else now)})
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = file.with_name(f".{file.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"games": games[-KEEP:]}, f)
        os.replace(tmp, file)
        return True
    except Exception:  # noqa: BLE001 — a note that fails is only a missing note
        return False

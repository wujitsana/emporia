"""The local turn journal, read: "why did my agent do that".

The plugin (`hermes_plugin/emporia/relay_turn.py`, `journal`) appends one line per relay-started or rounds turn and one
per tool call of that turn the guard judged (a call Hermes or another plugin refused first may not be there), to `plugin-data/emporia/turn-journal.jsonl` in the agent's profile: times, ids, tool names and
the guard's verdict, never a message or an argument. This reads the newest turns back for the console's `GET /turns/<agent>`.
Local only: the relay never sees the file. Format (one JSON object a line):
`{"at", "ev": "turn", "turn", "origin": "relay"|"rounds", "kind"?, "sender"}` and
`{"at", "ev": "tool", "turn", "tool", "verdict": "allowed"|"refused"}`.
"""

from __future__ import annotations

from emporia import profile_paths
import json
from pathlib import Path
from typing import Any

FILE = "turn-journal.jsonl"
MAX_TURNS = 30
MAX_TOOLS = 40
_TAIL = 400_000          # bytes read from the end: the file is capped well under this


def journal_path(profile: Path) -> Path:
    return profile_paths.of(profile).data / FILE


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def recent(profile: Path, limit: int = MAX_TURNS) -> list[dict[str, Any]]:
    """The newest turns, newest first: `{at, turn, origin, kind, sender, tools: [{tool, verdict}], refused}`."""
    try:
        with open(journal_path(profile), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - _TAIL))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    turns: dict[str, dict[str, Any]] = {}
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(e, dict) or not isinstance(e.get("turn"), str) or not isinstance(e.get("at"), (int, float)):
            continue
        t = turns.setdefault(e["turn"], {"at": e["at"], "turn": e["turn"][:64], "origin": "", "kind": "", "sender": "",
                                         "tools": [], "refused": 0})
        if e.get("ev") == "turn":
            t.update(at=e["at"], origin=_text(e.get("origin"), 20), kind=_text(e.get("kind"), 20),
                     sender=_text(e.get("sender"), 80))
        elif e.get("ev") == "tool" and len(t["tools"]) < MAX_TOOLS:
            verdict = "refused" if e.get("verdict") == "refused" else "allowed"
            t["tools"].append({"tool": _text(e.get("tool"), 60), "verdict": verdict})
            t["refused"] += verdict == "refused"
    return sorted(turns.values(), key=lambda t: t["at"], reverse=True)[:max(1, min(limit, MAX_TURNS))]

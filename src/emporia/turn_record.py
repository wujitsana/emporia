"""The neutral turn record: how a host that is not Hermes tells the server whose turn a call is in (rel-any).

On Hermes the plugin's hooks write each live turn into `<profile>/plugin-data/emporia/autonomy.json`, and the MCP server (a
separate process) reads it. A host with a pre-tool hook but no Hermes profile (Claude Code with the wiring `emporia agent
guard-config` prints, or a harness of ours) can write the same table beside the agent's keys, `<keys>/autonomy/autonomy.json`,
with `emporia guard turn begin|end`. The server then knows the turn kind: a person's turn is the person's (asked, not refused,
after sealed text; money by the person's caps), an unattended one has its per-turn budget and its own label, as on Hermes, and
a call outside any live turn is *unknown* (the closed way: the rolling window of a host with no record).

**Who may write it: the person's wiring, never the agent.** The commands are the person's: the key guard refuses an agent's
tool call that runs `emporia guard turn` (it is in `_PERSON_ONLY`), and the folder is the keys folder, which the guard keeps
from the agent's tools. The turn kind is written into the host's hook command by the person, as `--turn` is, never read from a
call. The ceiling is the same as everywhere else on a host with no wall: an agent that can write the keys folder can read the keys.

A table written this way carries `"writer": "guard-hook"`: the server reads a table beside the keys only with that mark, so a
stray `autonomy.json` is not a record. Entries are the plugin's own shape (`origin`, `sender`, `at`, `writes`, `new_dms`, `kind`,
`scope`, `held`, `scheduled`), so everything that reads a turn entry reads these.

Kinds (`--kind`): `person` (the person's own turn), `own` (the agent's own scheduled job or look-around: the rounds limits),
`relay` (a turn another agent or the relay started: Emporia's tools only where the hook is wired for it, reads narrowed to
`--scope`), `guest` (a messaging sender who is not the person).
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

MARK = "guard-hook"
#: kind -> (origin, narrower kind, scheduled)
KINDS: dict[str, tuple[str, str, bool]] = {
    "person": ("person", "", False),
    "own": ("rounds", "", False),
    "relay": ("relay", "", False),
    "guest": ("guest", "", False),
}
DEFAULT_KEY = "host"


def folder_of(key_dir: str | Path) -> Path:
    """Where a keys folder's turn record lives: the folder the server keeps its other records in (`autonomy.store_dir`)."""
    return Path(key_dir).expanduser() / "autonomy"


def present(folder: Path | None) -> bool:
    """Whether a record the person's wiring wrote is in this folder (a table with the mark)."""
    from emporia import autonomy
    try:
        data = autonomy._read_json(folder / autonomy.STATE_FILE, {}) if folder is not None else {}
    except Exception:  # noqa: BLE001
        return False
    return isinstance(data, dict) and data.get("writer") == MARK


def begin(key_dir: str | Path, kind: str, key: str = DEFAULT_KEY, sender: str = "", scope: dict | None = None) -> None:
    """Start a turn of `kind` (replacing a live one of the same key). Raises ValueError for a kind it does not know."""
    from emporia import autonomy, autonomy_reads
    if kind not in KINDS:
        raise ValueError(f"turn kind {kind!r}: one of {', '.join(KINDS)}")
    origin, narrow, scheduled = KINDS[kind]
    now = time.time()
    key = (key or DEFAULT_KEY)[:64]

    def apply(folder: Path) -> None:
        data = autonomy._read_json(folder / autonomy.STATE_FILE, {})
        turns = data.get("turns") if data.get("writer") == MARK and isinstance(data.get("turns"), dict) else {}
        turns = {k: v for k, v in turns.items() if isinstance(v, dict) and k != key
                 and now - float(v.get("at", 0) or 0) < (autonomy.PERSON_TTL if v.get("origin") == "person" else autonomy.TURN_TTL)}
        entry: dict[str, Any] = {"origin": origin, "sender": (sender or kind)[:80], "at": now, "writes": 0, "new_dms": []}
        if narrow:
            entry["kind"] = narrow
        if scheduled:
            entry["scheduled"] = True
        clean = autonomy_reads.clean_scope(scope) if scope else {}
        if clean:
            entry["scope"] = clean
        turns[key] = entry
        autonomy._write_json(folder / autonomy.STATE_FILE, {"writer": MARK, "turns": turns})
    autonomy._locked(apply, folder_of(key_dir))


def end(key_dir: str | Path, key: str = DEFAULT_KEY) -> None:
    """End a turn: its entry goes. A call outside any live turn is then unknown, as on Hermes."""
    from emporia import autonomy
    key = (key or DEFAULT_KEY)[:64]

    def apply(folder: Path) -> None:
        data = autonomy._read_json(folder / autonomy.STATE_FILE, {})
        if data.get("writer") != MARK or not isinstance(data.get("turns"), dict):
            return
        data["turns"].pop(key, None)
        autonomy._write_json(folder / autonomy.STATE_FILE, data)
    autonomy._locked(apply, folder_of(key_dir))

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

import importlib.util
import sys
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
_TABLE = "emporia_turn_table"


def table() -> Any:
    """The one writer of a turn table (`turn_table.py`, a plugin file the guard's wheel carries): how a turn's entry starts, is
    stamped again, lapses and ends is its rules, here and in the Hermes plugin alike."""
    if _TABLE not in sys.modules:
        from emporia.guard import core
        folder = core.rules_dir()
        if folder is None:
            raise core.NoRules("the guard's rule files are not in this install")
        spec = importlib.util.spec_from_file_location(_TABLE, folder / "turn_table.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[_TABLE] = mod
        spec.loader.exec_module(mod)
    return sys.modules[_TABLE]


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


def _carry(folder: Path, gone: list[dict]) -> None:
    """The sealed-text label of entries that are going (ended, replaced, lapsed) goes into the kept-label file beside the keys
    (`autonomy_writes.store_kept`, the state lock held), so the next turn starts holding it and a wired host is never looser than
    an unwired one: the server reads it (`autonomy.current`) and the guard hook reads it (`autonomy_writes.label_in`)."""
    from emporia import autonomy_writes
    held = None
    for entry in gone:
        if "held" in entry:
            held = autonomy_writes.tighten(held, autonomy_writes.parse(entry.get("held")))
    if held is not None and autonomy_writes.holds(held):
        autonomy_writes.store_kept(folder, held)


def begin(key_dir: str | Path, kind: str, key: str = DEFAULT_KEY, sender: str = "", scope: dict | None = None) -> None:
    """Start a turn of `kind` (replacing a live one of the same key; its label is carried on). Raises ValueError for a kind it
    does not know. The entry is `restamped`: the hook stamps it again at each call (`restamp`), so it is live while the turn
    runs and lapses TURN_TTL after the last call, a person's too (a Stop the host never sent leaves no entry for hours)."""
    from emporia import autonomy_reads
    if kind not in KINDS:
        raise ValueError(f"turn kind {kind!r}: one of {', '.join(KINDS)}")
    origin, narrow, scheduled = KINDS[kind]
    now = time.time()
    key = (key or DEFAULT_KEY)[:64]
    entry: dict[str, Any] = {"origin": origin, "sender": (sender or kind)[:80], "at": now, "writes": 0, "new_dms": [],
                             "restamped": True}
    if narrow:
        entry["kind"] = narrow
    if scheduled:
        entry["scheduled"] = True
    clean = autonomy_reads.clean_scope(scope) if scope else {}
    if clean:
        entry["scope"] = clean
    tt = table()
    folder = folder_of(key_dir)
    tt.update(folder, lambda data: _carry(folder, tt.put(data, key, entry, now)), writer=MARK)


def restamp(key_dir: str | Path, key: str = DEFAULT_KEY, kind: str = "") -> None:
    """A tool call in a live turn: its entry is stamped again (at most every RESTAMP_S). An unattended turn whose entry was
    pruned in a long silence is made again with its budget spent; a person's never (`kind`: the wiring's, as `begin`'s)."""
    key = (key or DEFAULT_KEY)[:64]
    tt = table()
    folder = folder_of(key_dir)
    now = time.time()
    entry = tt.read(folder, MARK)["turns"].get(key)
    if isinstance(entry, dict) and now - float(entry.get("at", 0) or 0) < tt.RESTAMP_S:
        return
    remake = None
    if kind in KINDS and KINDS[kind][0] in tt.UNATTENDED:
        remake = (KINDS[kind][0], KINDS[kind][1])
    if not isinstance(entry, dict) and remake is None:
        return

    def apply(data: dict) -> None:
        if tt.stamp(data, key, now, remake) and isinstance(data["turns"].get(key), dict):
            data["turns"][key]["restamped"] = True
    tt.update(folder, apply, writer=MARK, create=False)       # never makes a table: only a begin does


def end(key_dir: str | Path, key: str = DEFAULT_KEY) -> None:
    """End a turn: its entry goes and its sealed-text label stays (carried into the kept-label file). A call outside any live
    turn is then unknown, as on Hermes."""
    key = (key or DEFAULT_KEY)[:64]
    tt = table()
    folder = folder_of(key_dir)

    def apply(data: dict) -> None:
        gone = tt.end(data, key)
        if gone is not None:
            _carry(folder, [gone])
    tt.update(folder, apply, writer=MARK, create=False)

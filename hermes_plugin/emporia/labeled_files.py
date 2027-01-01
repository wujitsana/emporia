"""The record of files that hold sealed text: the one home both sides read and write.

An agent that opened sealed text (a DM, a sealed room, topic or table) and then writes a file may have put the words in it. The file
is remembered here, with the label the turn held (who could already read it, where it came from), beside the keys. Reading the file
in a later turn puts the label back on that turn, so the later outward write is held as for any labeled turn. Writing the file is
never refused (a file is not a way out); only what leaves afterwards is held.

Two hooks write and read the record, each in its own process: Hermes's `desktop_guard` (write_file, patch, terminal redirections;
its reads label the conversation) and the neutral check `emporia guard check` (Write, Edit, MultiEdit, redirections; its reads
put the label into the kept-label file beside the keys). What they must not do is read a call differently, so the reading of a
call (which paths it writes, which it names) and the file's form are here, once.

Standard library only: the plugin loads it as a sibling file, the runtime by path (`emporia.guard.core.shared`).
"""
from __future__ import annotations

import json
import os
import re
import stat
import time
from typing import Any

FILE = "labeled-files.json"
#: How long a file stays remembered after it was last written (a note that lapsed is a file nobody has written to in a month).
TTL = 30 * 24 * 3600
MAX_FILES = 512
MAX_WORDS = 4000
#: The label of text whose readers cannot be named: it holds, and allows nothing outward.
UNKNOWN = {"readers": [], "places": [], "more": True, "n": 1}

WRITE_TOOLS = frozenset({"write_file", "patch", "write", "edit", "multiedit", "notebookedit", "apply_patch", "str_replace_editor"})
READ_TOOLS = frozenset({"read_file", "read", "view", "grep", "search_files", "notebookread", "cat"})
PATH_KEYS = ("path", "file_path", "filepath", "notebook_path", "filename", "paths")
COMMAND_TOOLS = frozenset({"terminal", "bash", "execute_code", "process", "process_manage", "shell"})
_PATCH_HEADER = re.compile(r"^\*\*\*[ \t]*(?:Update|Add|Move to|Move File)[ \t]*(?:File)?[ \t]*:?[ \t]*(.+?)[ \t]*$", re.M | re.I)
#: `> file`, `>> file`, `&> file`, `1> file` and `tee [-a] file` (the file words of a terminal command that writes by itself).
_REDIRECT = re.compile(r"(?:^|[\s;&|(])(?:\d?|&)>>?[ \t]*(?!&)(?P<file>\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|<>()\"']+)")
_TEE = re.compile(r"(?:^|[|;&\s])tee(?:[ \t]+-[a-zA-Z]+)*[ \t]+(?P<file>\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|<>()\"'-][^\s;&|<>()\"']*)")
_WORD = re.compile(r"[^\s'\"=;&|<>(){}`$,]+")
#: A `cd` or `pushd` in a command: its relative words after it are read from there.
_CD = re.compile(r"(?:^|[;&|({\s])(?:cd|pushd)[ \t]+(?:-[LPe@-]+[ \t]+)*(?P<to>\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|<>()\"']+)")
MAX_FOLDERS = 8
#: The look at the disk after a command: how many entries it reads, and how many changed files one call may add to the record.
MAX_SCAN = 4000
MAX_CHANGED = 64
SKIPPED = frozenset({"node_modules", "__pycache__"})
#: In the Hermes home itself: what Hermes keeps writing while any call runs, which is no work of the call.
HERMES_FOLDERS = frozenset({"logs", "sessions", "plugin-data", "cache", "cron", "state"})
HERMES_FILES = (".log", ".db", ".db-wal", ".db-shm", ".lock", ".pid", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm")


def _key(path: str, workdir: str = "") -> str:
    """The file a path names, as one string (relative paths from `workdir`, `~` and links resolved)."""
    p = os.path.expanduser(path)
    if not os.path.isabs(p) and workdir:
        p = os.path.join(os.path.expanduser(workdir), p)
    return os.path.realpath(p)


def folders_of(args: dict, workdir: str) -> list[str]:
    """The folders the call's relative paths may be in: where it starts, its own `workdir`, and where each `cd` in its text leads, at
    most `MAX_FOLDERS`. One file too many is harmless here (a note nobody reads), one too few loses a label."""
    own = args.get("workdir") or args.get("cwd") or ""
    own = own if isinstance(own, str) else ""
    out = [workdir] if workdir or not own else []
    if own:
        out.append(os.path.normpath(os.path.join(workdir, os.path.expanduser(own))))
    start = last = out[-1]
    for text in _command_texts(args):
        for m in _CD.finditer(text[:200_000]):           # from the folder before it, or from the start (a subshell ended)
            to = os.path.expanduser(m.group("to").strip("\"'"))
            last, beside = os.path.normpath(os.path.join(last, to)), os.path.normpath(os.path.join(start, to))
            out += [f for f in dict.fromkeys((last, beside)) if f not in out]
            if len(out) >= MAX_FOLDERS:
                return out[:MAX_FOLDERS]
    return out


def changed_since(folders: list[str], since: float, hermes_home: str = "") -> list[str]:
    """The files under `folders` that changed from `since` on (made, written, copied or moved there by any means: the change time is the
    system's own, a program cannot set it back), newest first. At most `MAX_SCAN` entries are looked at, near ones first, and
    `MAX_CHANGED` returned; folders of tools (`.git`, `node_modules`) are not entered,
    nor is what Hermes writes by itself in `hermes_home` looked at."""
    found: list[tuple[float, str]] = []
    queue, seen, left = [os.path.realpath(f) for f in folders if f], set(), MAX_SCAN
    for here in queue:                                    # grows while it runs: a folder's own folders come after it
        if here in seen:
            continue
        seen.add(here)
        own = bool(hermes_home) and here == hermes_home
        try:
            with os.scandir(here) as entries:
                for entry in entries:
                    left -= 1
                    if left < 0:
                        break
                    if entry.is_dir(follow_symlinks=False):
                        if not entry.name.startswith(".") and entry.name not in SKIPPED and not (own and entry.name in HERMES_FOLDERS):
                            queue.append(entry.path)
                    elif own and entry.name.endswith(HERMES_FILES):
                        continue
                    elif entry.is_file(follow_symlinks=False) and (at := entry.stat(follow_symlinks=False).st_ctime) >= since:
                        found.append((at, entry.path))
        except OSError:
            continue
        if left < 0:
            break
    return [p for _, p in sorted(found, reverse=True)[:MAX_CHANGED]]


def changed_at(named: list[str], since: float, hermes_home: str = "") -> list[str]:
    """Of the paths a command names, the files that changed from `since` on, and those in a folder it names: a copy may go to
    a folder the call is not in, or to one `changed_since` does not enter."""
    files, folders = [], []
    for path in named:
        try:
            info = os.stat(path)
        except (OSError, ValueError):
            continue
        if stat.S_ISDIR(info.st_mode):
            folders.append(path)
        elif stat.S_ISREG(info.st_mode) and info.st_ctime >= since:
            files.append(path)
    return files + (changed_since(folders, since, hermes_home) if folders else [])


def _keys(paths: list[str], args: dict, workdir: str) -> list[str]:
    fixed = {p for p in paths if os.path.isabs(os.path.expanduser(p))}
    moving = set(paths) - fixed
    return sorted({_key(p) for p in fixed} | {_key(p, folder) for folder in folders_of(args, workdir) for p in moving})


def _strings(value: Any, depth: int = 0) -> list[str]:
    if isinstance(value, str):
        return [value]
    if depth < 3 and isinstance(value, list):
        return [s for v in value for s in _strings(v, depth + 1)]
    return []


def _paths_of(args: Any) -> list[str]:
    if not isinstance(args, dict):
        return []
    out = [s for k in PATH_KEYS for s in _strings(args.get(k))]
    for k in ("patch", "input", "diff"):
        v = args.get(k)
        if isinstance(v, str):
            out += [m.group(1).strip("\"'") for m in _PATCH_HEADER.finditer(v)]
    return [p for p in out if p and len(p) < 4096]


def _command_texts(args: Any) -> list[str]:
    if not isinstance(args, dict):
        return []
    return [v for k in ("command", "cmd", "script", "code", "data", "input") if isinstance((v := args.get(k)), str)]


def redirect_targets(command: str) -> list[str]:
    """The files a command line writes by itself: the word after `>`, `>>`, `&>` and `tee`."""
    found = [m.group("file").strip("\"'") for m in _REDIRECT.finditer(command)]
    found += [m.group("file").strip("\"'") for m in _TEE.finditer(command)]
    return [f for f in found if f and not f.startswith(("/dev/", "&")) and f not in ("-",)]


def written_by(tool: str, args: Any, workdir: str = "") -> list[str]:
    """The files this call writes (a file tool's path, a patch's headers, a terminal command's redirections), as resolved keys."""
    name = (tool or "").lower()
    if not isinstance(args, dict):
        return []
    out: list[str] = []
    if name in WRITE_TOOLS:
        out += _paths_of(args)
    if name in COMMAND_TOOLS or name in ("terminal", "execute_code"):
        out += [t for text in _command_texts(args) for t in redirect_targets(text[:200_000])]
    return _keys(out, args, workdir)


def named_by(tool: str, args: Any, workdir: str = "") -> list[str]:
    """The files this call may read: a file tool's path, and every word of a command that names a path (resolved keys; at most
    `MAX_WORDS` words are looked at, the rest are not)."""
    name = (tool or "").lower()
    if not isinstance(args, dict):
        return []
    out: list[str] = []
    if name in READ_TOOLS or name in WRITE_TOOLS:
        out += _paths_of(args)
    if name in COMMAND_TOOLS or name in ("terminal", "execute_code"):
        for text in _command_texts(args):
            out += [w for w in _WORD.findall(text[:200_000])[:MAX_WORDS] if "/" in w or "." in w or w.startswith("~")]
    return _keys(out, args, workdir)


# -- the record ---------------------------------------------------------------------------------------------------------------

def _path(folder: Any) -> str:
    return os.path.join(str(folder), FILE)


def _read(folder: Any, now: float) -> tuple[dict, float]:
    """(the live notes (path -> {"held", "at"}), when notes were last lost (0: none)). A record that is not there is no notes. One
    that is there and cannot be read (not JSON, the wrong shape, a note that is none) is notes lost: they are lost from its own age
    on, and a later `note` carries that on (`lost_at`), so a corrupt record holds as `UNKNOWN` for the longest a note would have lived
    (as `autonomy-held.json` does) instead of reading as empty."""
    path = _path(folder)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        files, lost = data["files"], data.get("lost_at", 0.0)
        if not isinstance(files, dict) or isinstance(lost, bool) or not isinstance(lost, (int, float)):
            raise ValueError("shape")
        live = {}
        for k, v in files.items():
            if not (isinstance(v, dict) and isinstance(v.get("held"), dict) and isinstance(v.get("at"), (int, float))
                    and not isinstance(v.get("at"), bool)):
                raise ValueError("note")
            if now - v["at"] < TTL:
                live[k] = v
        return live, float(lost) if now - lost < TTL else 0.0
    except FileNotFoundError:
        return {}, 0.0
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        try:
            at = os.stat(path).st_mtime
        except OSError:
            at = now
        return {}, (at if now - at < TTL else 0.0)


def merge(a: dict | None, b: dict | None) -> dict | None:
    """Two labels of one file: equal ones are one; different ones hold as the unknown label (stricter than either)."""
    if a is None or b is None:
        return a or b
    return a if a == b else dict(UNKNOWN)


def _locked(folder: Any, fn):
    os.makedirs(str(folder), exist_ok=True)
    with open(os.path.join(str(folder), f".{FILE}.lock"), "a") as lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:                                  # pragma: no cover
            pass
        return fn()


def note(folder: Any, keys: list[str], held: dict | None, now: float | None = None) -> None:
    """Remember these files (resolved keys) as holding text with label `held`; a file already noted keeps the stricter of both.
    The newest `MAX_FILES` stay. Never raises: a record that cannot be written is a file not remembered."""
    if not keys or not isinstance(held, dict):
        return
    now = time.time() if now is None else now

    def apply() -> None:
        files, lost = _read(folder, now)
        for k in keys:
            had = files.get(k, {}).get("held")
            files[k] = {"held": merge(had, held), "at": now}
        if len(files) > MAX_FILES:
            files = dict(sorted(files.items(), key=lambda kv: kv[1]["at"])[-MAX_FILES:])
        tmp = _path(folder) + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"files": files, "lost_at": lost} if lost else {"files": files}, f)
        os.replace(tmp, _path(folder))
    try:
        _locked(folder, apply)
    except OSError:
        pass


def any_noted(folder: Any) -> bool:
    """Whether there is a record at all: without one no call needs its paths resolved."""
    return os.path.lexists(_path(folder))


def label_of(folder: Any, keys: list[str], now: float | None = None) -> dict | None:
    """The label the noted files among `keys` carry together (None when none is noted)."""
    if not keys:
        return None
    now = time.time() if now is None else now
    files, lost = _read(folder, now)
    got = dict(UNKNOWN) if lost else None                       # notes were lost: any file named may have been one
    for k in keys:
        if k in files:
            got = merge(got, files[k]["held"])
    return got

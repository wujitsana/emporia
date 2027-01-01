"""Pin the folder: the edit that says on a call which folder it runs in, so the guard judges that same folder.

An explicit `workdir` wins over the terminal session's own folder, and an absolute path needs no folder, so a pinned call
cannot run anywhere the guard did not read. Pure: a call, the tracked folder and the backend in, an argument patch out.
Self-contained.
"""

from __future__ import annotations

import os
import re
from typing import Any

TERMINAL = "terminal"
#: The file tools and their one path argument.
PATH_TOOLS = frozenset({"read_file", "write_file", "patch", "search_files"})
#: Of those, the ones that read the folder itself when the path is empty.
_FOLDER_BY_DEFAULT = frozenset({"read_file", "search_files"})
#: What Hermes's terminal accepts in a `workdir` besides letters and digits; it refuses the call otherwise.
_WORKDIR_PUNCTUATION = frozenset("/\\:_-.~ +@=,")

#: A patch header as it can be rewritten: whole on its line, at column 0.
_FILE = re.compile(r"^(\*\*\*[ \t]*(?:Update|Add|Delete)[ \t]+File:[ \t]*)(\S.*)$", re.M)
_MOVE = re.compile(r"^(\*\*\*[ \t]*Move[ \t]+File:[ \t]*)(\S.*?)([ \t]*->[ \t]*)(\S.*)$", re.M)
#: Everything Hermes can read as a header (its reader of paths lets the spaces run over lines).
_READ_FILE = re.compile(r"^\*\*\*\s*(?:Update|Add|Delete)\s+File:\s*(.+)$", re.M)
_READ_MOVE = re.compile(r"^\*\*\*\s*Move\s+File:\s*(.+?)\s*->\s*(.+)$", re.M)


def _placed(path: str) -> bool:
    """Whether a file tool's path needs no folder: absolute, or from a home (`~`)."""
    return path.startswith("~") or os.path.isabs(path)


def _header_paths(patch: str) -> list[str]:
    return [*_READ_FILE.findall(patch), *(path for pair in _READ_MOVE.findall(patch) for path in pair)]


def _elsewhere(args: dict) -> bool:
    """A call sent to another machine (`device`): this host's folders mean nothing there."""
    return args.get("device") not in (None, "", "agent")


def anchored(tool_name: str, args: dict) -> bool:
    """Whether nothing in a terminal or file call is left for Hermes to read from a folder. A `~` workdir is not anchored:
    only the shell knows which home it is."""
    if tool_name == TERMINAL:
        workdir = args.get("workdir")
        return isinstance(workdir, str) and os.path.isabs(workdir)
    if tool_name not in PATH_TOOLS:
        return False
    path = args.get("path")
    if not path or isinstance(path, str) and not path.strip():
        if tool_name in _FOLDER_BY_DEFAULT:
            return False
    elif not isinstance(path, str) or not _placed(path):
        return False
    patch = args.get("patch")
    return not isinstance(patch, str) or all(_placed(p) for p in _header_paths(patch))


def _workdir(workdir: Any, folder: str) -> str | None:
    """The `workdir` to put on a terminal call, None to leave it. An absolute one stays; `~` is the shell's to read."""
    if workdir is not None and not isinstance(workdir, str):
        return None
    if workdir and (os.path.isabs(workdir) or workdir.startswith("~")):
        return None
    new = os.path.join(folder, workdir) if workdir else folder
    return new if all(c.isalnum() or c in _WORKDIR_PUNCTUATION for c in new) else None


def _patch_text(patch: str, folder: str) -> str | None:
    """The patch with its relative header paths from `folder`; None when a header cannot be rewritten for certain."""
    if "->" in folder or "\n" in folder or "\r" in folder:
        return None

    def full(path: str) -> str:
        return path if _placed(path) else os.path.join(folder, path)

    new = _FILE.sub(lambda m: m[1] + full(m[2]), patch)
    new = _MOVE.sub(lambda m: m[1] + full(m[2]) + m[3] + full(m[4]), new)
    return new if all(_placed(p) for p in _header_paths(new)) else None


def pin(tool_name: str, args: dict, folder: str, backend: str | None) -> dict | None:
    """The arguments to change so the call runs in `folder` (absolute, "" when not known), None for no change. Only for the
    local backend: elsewhere a host path would not exist. A call left relative is judged by the strict rule."""
    if backend != "local" or not os.path.isabs(folder) or _elsewhere(args):
        return None
    if tool_name == TERMINAL:
        workdir = _workdir(args.get("workdir"), folder)
        return None if workdir is None else {"workdir": workdir}
    if tool_name not in PATH_TOOLS:
        return None
    patch: dict = {}
    path = args.get("path")
    if path is None or isinstance(path, str) and not path.strip():
        if tool_name in _FOLDER_BY_DEFAULT:
            patch["path"] = folder
    elif isinstance(path, str) and not _placed(path):
        patch["path"] = os.path.join(folder, path)
    text = args.get("patch")
    if tool_name == "patch" and isinstance(text, str):
        new = _patch_text(text, folder)
        if new is None:
            return None                              # nothing pinned, so the whole call stays under the strict rule
        if new != text:
            patch["patch"] = new
    return patch or None

"""Where a call runs under `hermes_sdk`, which has no read of the terminal's own folder: the plugin decides it.

The folder tracked for a session starts as the configured one and follows the `"cwd"` finished terminal calls report. The
edit before each call (`pin`, by `folder_pin`) puts that folder on the call, and the guard judges what is on the call. An event
missed here can only run a command in another folder than the model expects. A call that reaches the guard still relative
is not guessed: `reach` has it read relative words wherever they could reach something protected (`guard_reach`).
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections import OrderedDict
from contextvars import ContextVar
from pathlib import Path
from typing import Any

try:
    from . import _common as common
    from . import folder_pin
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbors, by path
    import importlib.util as _ilu

    def _sibling(name: str):
        spec = _ilu.spec_from_file_location("emporia_" + name, Path(__file__).with_name(name + ".py"))
        module = _ilu.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    common, folder_pin = _sibling("_common"), _sibling("folder_pin")

TERMINAL = folder_pin.TERMINAL
MAX_SESSIONS = 512
MAX_RESULT = 4_000_000
MAX_FOLDER = 4096
#: The tools that resolve a relative word in a folder, and the arguments by which any other tool says it runs something.
_IN_A_FOLDER = frozenset({TERMINAL, "execute_code"}) | folder_pin.PATH_TOOLS | common.FILE_WRITE_TOOLS | common.PROCESS_TOOLS
_RUN_KEYS = frozenset({"command", "cmd", "argv", "code", "script", "shell", "workdir", "cwd"})


def _ended_in(result: Any, pinned: str | None) -> str | None:
    """The folder a terminal result says the command ended in: its `"cwd"`, which Hermes leaves out when the command stayed
    where it was started (`pinned`). None when neither says, or the result cannot be read."""
    try:
        if isinstance(result, str):
            if len(result) > MAX_RESULT:
                return None
            result = json.loads(result)
        if not isinstance(result, dict):
            return None
        folder = result.get("cwd", pinned)
        if isinstance(folder, str) and len(folder) <= MAX_FOLDER and os.path.isabs(folder) and os.path.isdir(folder):
            return folder
        return None
    except (ValueError, RecursionError, OSError):
        return None


class SdkFolders:
    """The folder provider (`_common.FOLDERS`) from finished calls and the SDK's session. `host_setting` is
    `services.host_settings.get`; every hook call reads the session inside `during`."""

    def __init__(self, host_setting: Any) -> None:
        self._setting = host_setting
        self._seen: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._lock = threading.Lock()
        self._call: ContextVar[tuple[Any, str]] = ContextVar("emporia_folder_call", default=(None, ""))

    @contextlib.contextmanager
    def during(self, ctx: Any, session_id: str = ""):
        """Handle one hook call of the session `session_id`, reading its session from `ctx`."""
        token = self._call.set((ctx, session_id or ""))
        try:
            yield
        finally:
            self._call.reset(token)

    def _key(self, task_id: str) -> tuple[str, str]:
        return (self._call.get()[1], task_id or "")

    # -- the edit before a call --
    def pin(self, tool_name: str = "", args: dict | None = None, task_id: str = "") -> dict | None:
        """The argument patch that puts the tracked folder on a call (`folder_pin.pin`), None to leave it. The entry runs it
        from `tool.edit_args`; an exception there refuses the call."""
        if tool_name != TERMINAL and tool_name not in folder_pin.PATH_TOOLS:
            return None
        return folder_pin.pin(tool_name, args or {}, self._known(task_id), self._setting("terminal.backend"))

    # -- what the events say --
    def observe(self, tool_name: str = "", args: dict | None = None, result: Any = None, task_id: str = "") -> None:
        """A tool call finished. A terminal call on the tracked folder (the pinned one) that reports no `"cwd"` stayed
        there. As in Hermes, a folder the model named for one command does not move the session."""
        args = args or {}
        if tool_name != TERMINAL or args.get("device") not in (None, "", "agent"):
            return
        asked = args.get("workdir")
        if asked and asked != self._known(task_id):
            return
        folder = _ended_in(result, asked or None)
        if folder is None:
            return
        key = self._key(task_id)
        with self._lock:
            self._seen[key] = folder
            self._seen.move_to_end(key)
            while len(self._seen) > MAX_SESSIONS:
                self._seen.popitem(last=False)

    def move(self, old_session_id: str = "", session_id: str = "") -> None:
        """Compression gave the session a new id."""
        if not old_session_id or not session_id or old_session_id == session_id:
            return
        with self._lock:
            for key in [k for k in self._seen if k[0] == old_session_id]:
                self._seen[(session_id, key[1])] = self._seen.pop(key)

    # -- what the guard asks --
    def call_folders(self, workdir: str = "", task_id: str = "", tool: str = "") -> list[str]:
        if workdir:
            return common._workdir_folders(workdir, lambda: self._folder(task_id, tool))
        return [self._folder(task_id, tool)]

    def reach(self, tool_name: str, args: dict, workdir: str = "") -> str | None:
        """None when the call says where it runs: a file call with nothing relative on the local backend, or an absolute
        folder on another call, or text for a process whose folders are known. The terminal takes only `workdir` (a `cwd` there says nothing), and the file tools and code
        execution take none. Else what stands before a relative word in the folder nobody knows. A call that runs nothing in
        a folder (a memory, a screenshot, a page to fetch) has no such word: it is read as `register`'s entry reads it."""
        if not (tool_name in _IN_A_FOLDER or _RUN_KEYS.intersection(args)):
            return None
        if tool_name in common.PROCESS_TOOLS and common.process_folders(args.get("session_id")):
            return None                              # the terminal was seen to start it: its folders are known
        if tool_name in folder_pin.PATH_TOOLS or tool_name == "execute_code":
            there = args.get("device") in (None, "", "agent") and self._local()
            return None if there and folder_pin.anchored(tool_name, args) else ""
        if os.path.isabs(workdir) and (tool_name != TERMINAL or folder_pin.anchored(tool_name, args)):
            return None
        return "" if workdir.startswith("~") else workdir

    def _local(self) -> bool:
        try:
            return self._setting("terminal.backend") == "local"
        except Exception:  # noqa: BLE001 — a backend that cannot be read is not known
            return False

    def _known(self, task_id: str) -> str:
        """The folder tracked for the session, as a command there would really run; "" when not known: a backend that is not
        local, no folder reported or configured, or a failed read."""
        try:
            ctx = self._call.get()[0]
            if not self._local():
                return ""
            with self._lock:
                folder = self._seen.get(self._key(task_id))
            if folder is None:
                folder = (ctx.session.cwd if ctx is not None else "") or self._setting("terminal.cwd")
            folder = os.path.expanduser(folder) if isinstance(folder, str) else ""
            return common.existing_folder(folder) if os.path.isabs(folder) else ""
        except Exception:  # noqa: BLE001 — the folder cannot be read
            return ""

    def _folder(self, task_id: str, tool: str) -> str:
        """`_known`, and the profile home where that is not known (or, for code execution, cannot be entered), as the guard
        reads a folder nobody knows."""
        folder = self._known(task_id)
        return folder or common._home_or_empty()

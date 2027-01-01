"""Where a call runs under `hermes_sdk`, which has no read of the terminal's own folder.

`ctx.session.cwd` is the configured folder and does not follow `cd`. A finished terminal call's result carries `"cwd"` when a
command changed the folder and nothing when it did not, so the session's folder is what those results said last. An event can
be missed (another plugin, a background process, a parallel call, a reload, a child that inherits a folder), so the answer is
never certain: `reach` has the guard read relative words wherever they could reach something protected too (`guard_reach`).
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
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("emporia__common", Path(__file__).with_name("_common.py"))
    common = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(common)

TERMINAL = "terminal"
MAX_SESSIONS = 512
MAX_RESULT = 4_000_000
MAX_FOLDER = 4096


def _reported(result: Any) -> tuple[bool, str | None]:
    """(whether the result says the folder changed, the folder, None when it cannot be told). A result nobody can read may
    have carried a change, so it counts as one to an unknown folder."""
    try:
        if isinstance(result, str):
            if len(result) > MAX_RESULT:
                return True, None
            result = json.loads(result)
        if not isinstance(result, dict):
            return True, None
        if "cwd" not in result:
            return False, None
        folder = result["cwd"]
        if isinstance(folder, str) and len(folder) <= MAX_FOLDER and os.path.isabs(folder) and os.path.isdir(folder):
            return True, folder
        return True, None
    except (ValueError, RecursionError, OSError):
        return True, None


class SdkFolders:
    """The folder provider (`_common.FOLDERS`) from finished calls and the SDK's session. `host_setting` is
    `services.host_settings.get`; a hook call reads the session inside `during`."""

    def __init__(self, host_setting: Any) -> None:
        self._setting = host_setting
        self._seen: OrderedDict[tuple[str, str], str | None] = OrderedDict()
        self._lock = threading.Lock()
        self._call: ContextVar[tuple[Any, str]] = ContextVar("emporia_folder_call", default=(None, ""))

    @contextlib.contextmanager
    def during(self, ctx: Any, session_id: str = ""):
        """Judge one hook call of the session `session_id`, reading its session from `ctx`."""
        token = self._call.set((ctx, session_id or ""))
        try:
            yield
        finally:
            self._call.reset(token)

    # -- what the events say --
    def observe(self, tool_name: str = "", result: Any = None, session_id: str = "", task_id: str = "") -> None:
        """A tool call finished."""
        if tool_name != TERMINAL:
            return
        changed, folder = _reported(result)
        if not changed:
            return
        key = (session_id or "", task_id or "")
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

    def drop(self, session_id: str = "") -> None:
        """The session ended."""
        with self._lock:
            for key in [k for k in self._seen if k[0] == session_id]:
                del self._seen[key]

    # -- what the guard asks --
    def call_folders(self, workdir: str = "", task_id: str = "", tool: str = "") -> list[str]:
        if workdir:
            return common._workdir_folders(workdir, lambda: self._folder(task_id, tool))
        return [self._folder(task_id, tool)]

    def reach(self, workdir: str = "") -> str | None:
        """An absolute `workdir` names the folder. Anything else starts from a folder that is not certain."""
        return None if os.path.isabs(os.path.expanduser(workdir)) else workdir

    def _folder(self, task_id: str, tool: str) -> str:
        """The folder last reported, else the configured one. A backend that is not local or cannot be read, a folder
        reported that could not be read and any failure are not known: the profile home, as a folder nobody knows is read."""
        try:
            ctx, session_id = self._call.get()
            if self._setting("terminal.backend") != "local":
                return common._home_or_empty()
            key = (session_id, task_id or "")
            with self._lock:
                seen, folder = key in self._seen, self._seen.get(key)
            if not seen:
                folder = (ctx.session.cwd if ctx is not None else "") or self._setting("terminal.cwd")
            folder = os.path.expanduser(folder) if isinstance(folder, str) else ""
            if not os.path.isabs(folder) or tool == "execute_code" and not common._usable(folder):
                return common._home_or_empty()
            return common.existing_folder(folder)
        except Exception:  # noqa: BLE001 — the folder cannot be read
            return common._home_or_empty()

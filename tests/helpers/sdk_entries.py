"""Both entries of the plugin, loaded side by side as packages, and one way to put a turn and a call through each."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

from tests.helpers import sdk_package

ALIAS = "emporia:admitted"


def _load(folder: Path, name: str, monkeypatch):
    spec = importlib.util.spec_from_file_location(name, folder / "__init__.py", submodule_search_locations=[str(folder)])
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, mod)
    for stale in [m for m in sys.modules if m.startswith(name + ".")]:
        monkeypatch.delitem(sys.modules, stale)
    spec.loader.exec_module(mod)
    return mod


class Sdk:
    """The plugin folder, set up with services that answer from the test's environment."""

    def __init__(self, dest: Path, name: str, monkeypatch, home: str, cwd: str) -> None:
        self.folder = sdk_package.build(dest)
        self.mod = _load(self.folder, name, monkeypatch)
        self.plugin = self.mod.plugin
        settings = {"terminal.backend": "local", "terminal.cwd": cwd}
        self.services = SimpleNamespace(
            secrets=SimpleNamespace(get=os.environ.get, set=os.environ.__setitem__),
            host_settings=SimpleNamespace(get=settings.get), profile_home=Path(home),
            inventory=lambda: SimpleNamespace(tools=(), platforms=()))
        self.cwd = cwd
        self.origins: dict[str, SimpleNamespace] = {}
        self.cleanup = [fn(SimpleNamespace(services=self.services)) for fn in self.plugin.setups]

    def ctx(self, session: str, platform: str = "cli"):
        origin = self.origins.get(session)
        return SimpleNamespace(platform=platform, services=self.services, session=SimpleNamespace(
            session_id=session, origin=origin, cwd=self.cwd, turn_origin="", fork_origin="", turn_client=None,
            viewers=(), source="", surface="", cron=None, in_delegated_child=lambda: False))

    def _run(self, event: str, ctx, record) -> list:
        return [fn(ctx, record) for name, fn in self.plugin.hooks if name == event]

    def begin(self, session: str, platform: str, sender: str, message: str = "hello", chat: str = ""):
        """`platform` "emporia": Hermes names the one admitted id; `sender` is who the link says wrote the chat's
        message ("" for none, as an unnamed stranger)."""
        if platform == "emporia":
            self.origins[session] = SimpleNamespace(platform="emporia", chat_id=chat, user_id=ALIAS, chat_type="dm",
                                                    thread_id="", user_name=sender)
            if sender:
                scope = sys.modules[self.mod.__name__ + ".wake_scope"]
                scope.carried(chat, "m-" + session, sender)
                scope.working(chat, "m-" + session)
            sender = ALIAS
        out = self._run("before_start", self.ctx(session, platform), SimpleNamespace(
            session_id=session, task_id=session, platform=platform, sender_id=sender, user_message=message, model="m",
            conversation_history=[], is_first_turn=True, parent_session_id=""))
        return next((("block", v.message) for v in out if v is not None and type(v).__name__ == "BlockTurn"), None)

    def call(self, session: str, tool: str, args: dict):
        """The argument edit first, then the decisions in declaration order over the final arguments."""
        args = dict(args)
        event = SimpleNamespace(tool_name=tool, args=args, task_id=session, session_id=session, tool_call_id="c",
                                turn_id="u", api_request_id="a")
        for edit in self._run("edit_args", self.ctx(session), event):
            if edit is not None:
                event.args = {**args, **edit.args}
        self.final = event.args
        for out in self._run("before_call", self.ctx(session), event):
            if out is not None:
                return ("block" if type(out).__name__ == "ToolBlock" else "approve"), out.message
        return None

    def result(self, session: str, tool: str, result: str, args: dict | None = None) -> str:
        """The transforms chain: each one reads what the one before it left."""
        for name, fn in self.plugin.hooks:
            if name == "transform_result":
                out = fn(self.ctx(session), SimpleNamespace(tool_name=tool, args=args or {}, result=result,
                                                            session_id=session, task_id=session, status="ok"))
                result = result if out is None else out.text
        return result

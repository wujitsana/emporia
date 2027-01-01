"""A stand-in `hermes_sdk` (the tests' Python has none): the records the SDK entry builds and a `Plugin` that keeps its
declarations in order. That the real one takes the same shape was shown in a real Hermes, not here."""

from __future__ import annotations

import dataclasses
import sys
from types import ModuleType, SimpleNamespace


def _record(name: str, *fields: str):
    return dataclasses.make_dataclass(name, [(f, object, dataclasses.field(default=None)) for f in fields], frozen=True)


def _platform() -> ModuleType:
    mod = ModuleType("hermes_sdk.platform")
    mod.Inbound = _record("Inbound", "chat_id", "user_id", "text", "message_id", "chat_name", "user_name",
                          "allow_gateway_control", "user_id_alt")
    mod.Receipt = _record("Receipt", "success", "message_id")
    mod.ChatInfo = _record("ChatInfo", "name", "kind")
    mod.PlatformTraits = _record("PlatformTraits", "platform_hint", "emoji", "pii_safe")
    mod.Platform = _record("Platform", "name", "label", "available", "create", "configured", "seed", "credential",
                           "allowed_users_env", "required_env", "install_hint", "traits")
    return mod


@dataclasses.dataclass(frozen=True)
class CliArgument:
    name: str
    help: str = ""
    flag: bool = False
    default: object = None
    choices: tuple = ()
    optional: bool = False

    @property
    def dest(self) -> str:
        return self.name.removeprefix("--").replace("-", "_")


CliResult = dataclasses.make_dataclass("CliResult", [("text", str, ""), ("status", int, 0)], frozen=True)


class Plugin:
    def __init__(self) -> None:
        self.setups, self.hooks, self.platforms, self.skills, self.commands = [], [], [], [], []
        self.redactions, self.session_envs = [], []
        self.cli = {}

    def setup(self, fn):
        self.setups.append(fn)
        return fn

    def on(self, event: str):
        def declare(fn):
            self.hooks.append((event, fn))
            return fn
        return declare

    def platform(self, declared):
        self.platforms.append(declared)

    def skill(self, name, path, *, description=""):
        self.skills.append((name, path, description))

    def redaction_patterns(self, patterns):
        self.redactions += patterns

    def session_env(self, names, resolver):
        self.session_envs.append((names, resolver))

    def cli_command(self, name, description="", *, arguments=()):
        def declare(fn):
            assert name not in self.cli
            self.cli[name] = (description, arguments, fn)
            return fn
        return declare

    def command(self, name, description="", **_kw):
        def declare(fn):
            self.commands.append((name, fn))
            return fn
        return declare


def install(monkeypatch) -> None:
    """Put the stand-in where `import hermes_sdk` finds it, for one test."""
    hooks = ModuleType("hermes_sdk.hooks")
    hooks.tool = SimpleNamespace(before_call="before_call", edit_args="edit_args", finished="finished",
                                 transform_result="transform_result")
    hooks.turn = SimpleNamespace(before_start="before_start", reply_ready="reply_ready")
    hooks.session = SimpleNamespace(compacted="compacted", close="close")
    hooks.subagent = SimpleNamespace(started="subagent_started", stopped="subagent_stopped")
    for name, field in (("ToolBlock", ("message",)), ("RequestApproval", ("message", "rule_key")),
                        ("BlockTurn", ("message",)), ("ReplaceResult", ("text",)), ("ModifyArgs", ("args",))):
        setattr(hooks, name, _record(name, *field))
    sdk = ModuleType("hermes_sdk")
    sdk.Plugin, sdk.hooks, sdk.platform = Plugin, hooks, _platform()
    sdk.CliArgument, sdk.CliResult = CliArgument, CliResult
    for name, mod in (("hermes_sdk", sdk), ("hermes_sdk.hooks", hooks), ("hermes_sdk.platform", sdk.platform)):
        monkeypatch.setitem(sys.modules, name, mod)

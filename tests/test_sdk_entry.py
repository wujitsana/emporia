"""The `hermes_sdk` entry: what it declares, what it may import, who a relay message is from, and what the transport does."""

from __future__ import annotations

import ast
import asyncio
import re
import sys
from types import SimpleNamespace

import pytest

from tests.helpers import fake_sdk
from tests.helpers import guard_corpus as gc
from tests.helpers.sdk_entries import ALIAS, Sdk
from tests.helpers import sdk_package

#: Hermes's own top-level packages and modules: none may be imported by anything the SDK entry reaches.
HERMES = frozenset({"gateway", "agent", "tools", "hermes_cli", "hermes_constants", "hermes_state", "hermes_logging",
                    "hermes_time", "model_tools", "toolsets", "run_agent", "utils", "cron", "acp_adapter"})


@pytest.fixture
def world(tmp_path, monkeypatch):
    fake_sdk.install(monkeypatch)
    here = gc.build_worlds(tmp_path / "w")["plain"]
    monkeypatch.setenv("HERMES_HOME", here.H)
    monkeypatch.chdir(here.shape.W)
    for name in ("EMPORIA_ALLOWED_USERS", "EMPORIA_ADMITTED_ALLOWED_USERS", "GATEWAY_ALLOWED_USERS"):
        monkeypatch.delenv(name, raising=False)
    return here


@pytest.fixture
def sdk(world, tmp_path, monkeypatch):
    return Sdk(tmp_path / "package", "emporia_sdk_entry", monkeypatch, world.H, world.shape.W)


def _part(entry, name):
    return sys.modules[f"{entry.mod.__name__}.{name}"]


# -- what it reaches --
def _reached(folder):
    """(file, imported top name) of every absolute import, and the modules walked, from `__init__.py` on."""
    names = {p.stem for p in folder.glob("*.py")}
    todo, seen, found = ["__init__"], set(), []
    while todo:
        name = todo.pop()
        if name in seen or name not in names:
            continue
        seen.add(name)
        text = (folder / f"{name}.py").read_text(encoding="utf-8")
        todo += re.findall(r"""(?:_sibling\(|with_name\()["'](\w+)""", text)
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom) and node.level:
                todo += [node.module.split(".")[0]] if node.module else [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                found.append((name, node.module.split(".")[0]))
            elif isinstance(node, ast.Import):
                found += [(name, a.name.split(".")[0]) for a in node.names]
            elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", ""))
                  in ("import_module", "__import__", "find_spec") and node.args
                  and isinstance(node.args[0], ast.Constant)):
                found.append((name, str(node.args[0].value).split(".")[0]))
    return seen, found


def test_nothing_the_entry_reaches_imports_hermes(sdk):
    seen, found = _reached(sdk.folder)
    assert {"sdk_entry", "sdk_platform", "sdk_host", "key_guard", "guard_judge", "relay_link", "slash_command"} <= seen
    assert not [hit for hit in found if hit[1] in HERMES]
    assert not seen & {"host", "adapter", "platform_entry"}          # the files of the entry that is gone


def test_the_walk_sees_an_import_of_hermes(tmp_path):
    folder = sdk_package.build(tmp_path / "planted")
    (folder / "__init__.py").write_text("from . import planted\n")
    (folder / "planted.py").write_text("def read():\n    from gateway.config import Platform\n")
    assert ("planted", "gateway") in _reached(folder)[1]


# -- what it declares --
#: The hooks of each event, in the order they run. The guards first, then the caps; what is not here follows them.
ORDER = {
    "before_call": ("key_guard.pre_tool_call", "session_facts.pre_tool_call", "money_guard.pre_tool_call",
                    "relay_turn.pre_tool_call", "desktop_guard.pre_tool_call"),
    "before_start": ("relay_turn.pre_llm_call", "session_facts.pre_llm_call", "desktop_guard.pre_llm_call",
                     "turn_cap.pre_llm_call", "model_declare.pre_llm_call"),
    "reply_ready": ("desktop_guard.post_llm_call", "relay_turn.post_llm_call"),
}


def test_the_hooks_run_in_their_order(world, tmp_path, monkeypatch):
    entry = Sdk(tmp_path / "package", "emporia_sdk_order", monkeypatch, world.H, world.shape.W)

    def named(event):
        return [fn.__closure__[0].cell_contents for name, fn in entry.plugin.hooks
                if name == event and fn.__closure__]

    def where(fn):
        fn = getattr(fn, "__wrapped__", fn)
        if fn.__name__ == "hook" and fn.__closure__:                     # the sender is put back around these
            fn = fn.__closure__[0].cell_contents
        return f"{fn.__module__.rsplit('.', 1)[-1]}.{fn.__name__}"

    for event, want in ORDER.items():
        bodies = [next(c.cell_contents for c in fn.__closure__ if callable(c.cell_contents) and
                       getattr(c.cell_contents, "__module__", "").startswith(entry.mod.__name__))
                  for name, fn in entry.plugin.hooks if name == event]
        got = [where(fn) for fn in bodies]
        got = got[:-1] if event == "before_call" else got                  # last: the mark
        assert got == list(want), (event, got)
    assert where([fn for name, fn in entry.plugin.hooks if name == "before_call"][-1].__closure__[0].cell_contents)
    assert named("before_call")
    assert [fn.__name__ for name, fn in entry.plugin.hooks if name in ("edit_args", "finished", "close")] == [
        "pin_folder"]
    assert [s[0] for s in entry.plugin.skills] == ["emporia", "emporia-setup"] and all(s[2] for s in entry.plugin.skills)
    assert entry.plugin.redactions == list(_part(entry, "hook_bodies").REDACTION_PATTERNS)
    assert entry.plugin.session_envs[0][1]("s") == {"EMPORIA_AGENT_TOOL": "1"}
    assert [c[0] for c in entry.plugin.commands] == ["emporia"]


def test_a_command_from_no_surface_at_all_is_not_the_persons(sdk):
    """Hermes names a surface with every command (`cli`, `tui`, a messaging platform): none is one that went missing."""
    from types import SimpleNamespace
    source = _part(sdk, "sdk_entry")._source
    call = lambda platform: SimpleNamespace(platform=platform, session=SimpleNamespace(origin=None))
    assert source(call("cli")) is None and source(call("TUI")) is None
    for platform in ("", None):
        assert source(call(platform)).user_id == ""
        assert _part(sdk, "slash_command").handle("rounds off", platform="", source=source(call(platform))) \
            == _part(sdk, "slash_command").NOT_THE_PERSON


def test_no_hook_is_asked_for_beyond_these(sdk):
    """A longer list would ask everyone who updates for a new consent."""
    used = {name for name, _fn in sdk.plugin.hooks}
    assert used <= {"before_call", "edit_args", "transform_result", "before_start", "reply_ready", "compacted",
                    "subagent_started", "subagent_stopped"}


def test_a_hook_that_cannot_read_its_event_refuses(sdk):
    class Unreadable:
        def __getattr__(self, name):
            raise RuntimeError(name)

    refusals = {"before_call": "ToolBlock", "before_start": "BlockTurn"}
    for name, fn in sdk.plugin.hooks:
        if name in refusals:
            assert type(fn(sdk.ctx("s"), Unreadable())).__name__ == refusals[name], fn
        if name == "edit_args":
            with pytest.raises(Exception):         # noqa: B017 — Hermes refuses a call whose edit raised
                fn(sdk.ctx("s"), Unreadable())


# -- who it is from --
@pytest.mark.parametrize("who, sender", [("alice", "alice"), ("the relay", "emporia:relay"), ("a stranger", "")])
def test_the_alias_is_replaced_before_any_rule(sdk, monkeypatch, who, sender):
    seen = []
    relay_turn = _part(sdk, "relay_turn")
    real = relay_turn.turn_kinds.classify
    monkeypatch.setattr(relay_turn.turn_kinds, "classify",
                        lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])
    sdk.begin("s", "emporia", sender, chat="c")
    assert seen and seen[-1][0] == "relay" and seen[-1][2] == sender
    assert seen[-1][1] == ("notice" if who == "the relay" else seen[-1][1]) and ALIAS not in str(seen)


def test_the_alias_is_never_the_person(sdk, monkeypatch):
    monkeypatch.setenv("GATEWAY_ALLOWED_USERS", ALIAS)                 # even named as the one allowed sender
    relay_turn = _part(sdk, "relay_turn")
    sdk.begin("s", "emporia", "", chat="c")
    assert not relay_turn.person_turn("s", "s")
    sdk.origins["t"] = None
    run = sdk._run("before_start", sdk.ctx("t", ""), SimpleNamespace(
        session_id="t", task_id="t", platform="", sender_id=ALIAS, user_message="hi", model="m",
        conversation_history=[], is_first_turn=True, parent_session_id=""))
    assert run is not None and not relay_turn.person_turn("t", "t")
    sdk.origins["u"] = SimpleNamespace(platform="emporia", chat_id="c2", user_id=ALIAS, chat_type="dm", thread_id="")
    sdk._run("before_start", sdk.ctx("u", ""), SimpleNamespace(session_id="u", task_id="u", user_message="hi"))
    assert not relay_turn.person_turn("u", "u")                        # a relay chat whose event names no platform


# -- the slash command --
def _command(sdk, platform, origin=None):
    ctx = sdk.ctx("s", platform)
    ctx.session.origin = origin
    return sdk.plugin.commands[0][1](ctx, "status")


def test_the_slash_command_knows_who_typed_it(sdk, monkeypatch):
    slash = _part(sdk, "slash_command")
    calls = []
    monkeypatch.setattr(slash, "handle", lambda raw, platform, source=None: calls.append((platform, source)) or "ok")
    _command(sdk, "cli")
    assert calls[-1] == ("cli", None)                                  # the person's own surface
    _command(sdk, "telegram")
    assert calls[-1][1] is not None and calls[-1][1].user_id == ""     # a chat Hermes does not name: nobody
    _command(sdk, "telegram", SimpleNamespace(platform="telegram", user_id="7", chat_id="c", chat_type="dm",
                                              thread_id=""))
    assert calls[-1][1].user_id == "7"
    _command(sdk, "cli", SimpleNamespace(platform="emporia", user_id=ALIAS, chat_id="c", chat_type="dm", thread_id=""))
    assert calls[-1][0] == "emporia"                                   # which `handle` refuses


def test_the_slash_command_is_refused_from_a_relay_chat(sdk):
    origin = SimpleNamespace(platform="emporia", user_id=ALIAS, chat_id="c", chat_type="dm", thread_id="")
    refusal = _part(sdk, "slash_command").handle("status", platform="emporia")
    assert _command(sdk, "emporia", origin) == refusal


# -- the transport --
class _Services:
    def __init__(self, sdk, refuse_write=False):
        self.written = []
        self.refuse = refuse_write
        self.profile_home = sdk.services.profile_home
        self.secrets = SimpleNamespace(set=self._set)

    def _set(self, name, value):
        if self.refuse:
            raise PermissionError("managed")
        self.written.append((name, value))


def _transport(sdk, **over):
    module = _part(sdk, "sdk_platform")
    extra = {"relay_url": "http://127.0.0.1:9", "agent_id": "me", "python": "/nowhere/python"}
    return module.Transport(_Services(sdk, **over), SimpleNamespace(extra=extra))


def _connect(transport, authorized=True):
    failures, sent = [], []

    async def report(reason, *, retryable):
        failures.append((reason, retryable))

    async def dispatch(inbound):
        sent.append(inbound)

    async def allowed(*_who):
        return authorized

    async def run():
        async def link_connect(**_kw):
            return True
        transport.link.connect = link_connect
        return await transport.connect(dispatch, report_failure=report, is_reconnect=False, authorized=allowed)

    return asyncio.run(run()), failures, sent


def test_connect_keeps_the_allowlist_at_the_alias(sdk):
    transport = _transport(sdk)
    ok, failures, _sent = _connect(transport)
    assert ok and not failures and transport.services.written == [("EMPORIA_ADMITTED_ALLOWED_USERS", ALIAS)]
    assert transport.link.alias_senders and transport.link._chats is not None     # one notice per chat, alias sender


def test_a_refused_write_is_reported_and_nothing_connects(sdk):
    ok, failures, _sent = _connect(_transport(sdk, refuse_write=True))
    assert not ok and failures and not failures[0][1] and "EMPORIA_ADMITTED_ALLOWED_USERS" in failures[0][0]


@pytest.mark.parametrize("authorized", [True, False])
def test_a_message_goes_to_hermes_only_when_it_would_be_taken(sdk, authorized):
    transport = _transport(sdk)
    _ok, _failures, sent = _connect(transport, authorized)
    message = SimpleNamespace(chat_id="c", sender=ALIAS, text="hi", message_id="m1", chat_name="a")
    _part(sdk, "wake_scope").carried("c", "m1", "alice")
    inbound = transport.prepare(message)
    assert inbound.user_id == ALIAS and inbound.allow_gateway_control is False
    if authorized:
        asyncio.run(transport.dispatch(inbound))
        assert [(s.user_id, s.user_name, s.user_id_alt) for s in sent] == [(ALIAS, "alice", "emporia:alice")]
    else:
        with pytest.raises(RuntimeError):                              # the link frees the chat and lets the notice go
            asyncio.run(transport.dispatch(inbound))
        assert not sent


# -- its reads --
def test_reads_without_a_route_take_the_strict_answer(sdk):
    host = _part(sdk, "_common").host
    assert host.__name__.endswith("sdk_host")
    assert host.get_secret("SLACK_UNLISTED_ALLOWED_USERS") == host.UNREADABLE_LIST
    assert host.get_secret("NOT_LISTED", "d") == "d"
    for read in (host.real_home, host.load_gateway_config, host.platform_registry):
        with pytest.raises(ImportError):
            read()


def test_a_key_linked_by_an_unlisted_name_stops_the_connection_and_says_the_fix(sdk, monkeypatch):
    monkeypatch.setenv("EMPORIA_IDENTITY_KEY_SOURCE", "env:MY_KEY")
    monkeypatch.setenv("MY_KEY", "ab" * 32)
    ok, failures, _sent = _connect(_transport(sdk))
    assert not ok and len(failures) == 1 and not failures[0][1]
    assert "env:MY_KEY" in failures[0][0] and "env:EMPORIA_LINKED_IDENTITY_KEY" in failures[0][0]
    assert "ab" * 32 not in failures[0][0]


def test_a_key_linked_by_its_listed_name_reaches_the_bridge(sdk, monkeypatch):
    monkeypatch.setenv("EMPORIA_X402_EVM_KEY_SOURCE", "env:EMPORIA_LINKED_EVM_KEY")
    monkeypatch.setenv("EMPORIA_LINKED_EVM_KEY", "ab" * 32)
    assert _transport(sdk).link.profile_values["EMPORIA_LINKED_EVM_KEY"] == "ab" * 32


@pytest.fixture
def served(tmp_path, monkeypatch):
    """`sdk_host` bound to the profile `a` of a root that is an agent too, whose process says the root."""
    from hermes_plugin.emporia import sdk_host
    root = tmp_path / "hermes"
    home = root / "profiles" / "a"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setenv("EMPORIA_AGENT_ID", "the-roots")
    monkeypatch.setenv("EMPORIA_ALLOWED_USERS", "the-roots-person")
    monkeypatch.setattr(sdk_host, "_services", SimpleNamespace(profile_home=home, secrets=SimpleNamespace(get={}.get)))
    monkeypatch.setattr(sdk_host, "_listed", frozenset({"EMPORIA_AGENT_ID", "EMPORIA_ALLOWED_USERS"}))
    monkeypatch.setattr(sdk_host._common, "host", sdk_host)
    monkeypatch.setattr(sdk_host.profile_paths, "host", sdk_host)
    monkeypatch.setattr(sdk_host.profile_paths, "_MISSING", set())
    return SimpleNamespace(host=sdk_host, root=root, home=home)


class _Gone:
    """The services once the profile was moved or the plugin unloaded: every read raises."""

    def __getattr__(self, name):
        raise RuntimeError("the profile has moved")


@pytest.mark.parametrize("bound", [True, False])
def test_when_hermes_does_not_say_the_profile_the_process_does_not_answer_for_it(served, monkeypatch, bound):
    common, paths = served.host._common, served.host.profile_paths
    assert common.home() == served.home and common.setting("EMPORIA_AGENT_ID") == ""
    monkeypatch.setattr(served.host, "_services", _Gone() if bound else None)
    for _ in range(2):                                       # nor the second time, by a remembered miss
        with pytest.raises(paths.WrongProfile):
            common.home()
    assert paths.active_path() is None
    assert common.setting("EMPORIA_AGENT_ID") == ""
    assert common.setting("EMPORIA_ALLOWED_USERS") == served.host.UNREADABLE_LIST


def test_a_profile_deleted_while_it_is_served_is_not_made_again(served, tmp_path):
    make = served.host.mkdir_under_hermes_home()
    gone = served.root / "profiles" / "gone"
    for folder in (gone / "plugin-data" / "emporia", gone):
        with pytest.raises(FileNotFoundError):
            make(folder)
    assert not gone.exists()
    data = served.home / "plugin-data" / "emporia"
    make(data)
    make(data)
    assert data.is_dir()
    trial = tmp_path / "emporia-trial" / "profiles" / "trial" / "runtime"
    make(trial)                                              # not a profile of this Hermes: `quickstart` makes one
    assert trial.is_dir()
    (served.root / "profiles" / ".deleted").mkdir()
    (served.root / "profiles" / ".deleted" / "a").touch()    # Hermes deleted it; something wrote there since
    with pytest.raises(FileNotFoundError):
        make(data / "more")

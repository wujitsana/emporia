"""`hermes emporia` under both entries: one table, the same values read, and what the SDK entry does with the terminal."""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from tests.helpers import fake_sdk
from tests.helpers.sdk_entries import Sdk
from tests.helpers.plugin import PLUGIN, load_plugin_module

PY = sys.executable


@pytest.fixture
def sdk(tmp_path, monkeypatch):
    fake_sdk.install(monkeypatch)
    home = tmp_path / "profiles" / "a"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("model: x\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_PLUGIN_HOST_PROCESS", raising=False)
    return Sdk(tmp_path / "package", "emporia_sdk_cli_entry", monkeypatch, str(home), str(tmp_path))


def _part(sdk, name):
    return sys.modules[f"{sdk.mod.__name__}.{name}"]


def _legacy_tree():
    parser = argparse.ArgumentParser(prog="hermes emporia")
    load_plugin_module("setup_cli").register_cli(parser)
    return parser, next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices


def _values(sdk, command: str, given: dict) -> dict:
    """What Hermes hands the handler of `command` when the person gave `given`."""
    _description, arguments, _fn = sdk.plugin.cli[command]
    out = {a.dest: (False if a.flag else a.default) for a in arguments}
    assert set(given) <= set(out), given
    return {**out, **given}


def _ctx(interactive=False, interrupted=False, said=None):
    return SimpleNamespace(interactive=interactive, wait=lambda _s=None: interrupted,
                           echo=(said if said is not None else []).append)


def _run(sdk, command: str, ctx=None, **given):
    return sdk.plugin.cli[command][2](ctx or _ctx(), _values(sdk, command, given))


# -- one table --
def test_both_entries_have_the_same_commands_and_options(sdk):
    _parser, legacy = _legacy_tree()
    declared = {name.removeprefix("emporia "): row for name, row in sdk.plugin.cli.items() if name != "emporia"}
    assert list(declared) == list(legacy) and "emporia" in sdk.plugin.cli
    words = _part(sdk, "sdk_cli")._WORDS
    for name, (_description, arguments, _fn) in declared.items():
        theirs = [a for a in legacy[name]._actions if a.dest != "help"]
        rest = [a for a in theirs if a.nargs == argparse.REMAINDER]
        mine = [a for a in arguments if a.name not in words]
        assert [a.name for a in mine] == [(a.option_strings or [a.dest])[0] for a in theirs if a not in rest], name
        assert bool(rest) == (len(mine) < len(arguments)), name
        for own, their in zip(mine, (a for a in theirs if a not in rest), strict=True):
            assert (own.help, tuple(own.choices), own.flag) == (their.help, tuple(their.choices or ()), their.nargs == 0), name


@pytest.mark.parametrize("line,command,given", [
    ("status", "emporia status", {}),
    ("doctor --all", "emporia doctor", {"all": True}),
    ("update --rollback", "emporia update", {"rollback": True}),
    ("notices", "emporia notices", {}),
    ("notices on --deliver push --every 1h", "emporia notices", {"action": "on", "deliver": "push", "every": "1h"}),
    ("setup --agent-profile b --relay https://r.example", "emporia setup",
     {"agent_profile": "b", "relay": "https://r.example"}),
    ("wallet backup shop", "emporia wallet", {"arg1": "backup", "arg2": "shop"}),
])
def test_a_command_reads_the_same_values(sdk, line, command, given):
    parser, _choices = _legacy_tree()
    cli = _part(sdk, "sdk_cli")
    row = next(c for c in _part(sdk, "cli_table").COMMANDS if f"emporia {c.name}" == command)
    assert vars(cli.namespace(row, _values(sdk, command, given))) == vars(parser.parse_args(line.split()))


# -- running --
def test_a_command_returns_its_exit_code(sdk, monkeypatch, capsys):
    assert _run(sdk, "emporia").status == 1 and "Runtime : not installed" in capsys.readouterr().out
    assert _run(sdk, "emporia status").status == 1
    monkeypatch.setattr(_part(sdk, "setup_cli"), "dispatch", lambda _args: -2)
    assert _run(sdk, "emporia status").status == 254          # as `sys.exit(-2)` shows a child ended by a signal


def test_setups_two_ways_of_naming_a_profile_exclude_each_other(sdk):
    got = _run(sdk, "emporia setup", agent_profile="b", here=True)
    assert got.status == 2 and "not allowed with argument --agent-profile" in got.text


def test_ctrl_c_ends_with_130(sdk, monkeypatch):
    def pressed(_args):
        raise KeyboardInterrupt
    monkeypatch.setattr(_part(sdk, "setup_cli"), "dispatch", pressed)
    assert _run(sdk, "emporia status").status == 130


@pytest.mark.parametrize("hosted", ["marked", "a person, no terminal"])
def test_a_plugin_host_runs_only_what_changes_nothing(sdk, monkeypatch, hosted):
    ran = []
    monkeypatch.setattr(_part(sdk, "setup_cli"), "dispatch", lambda args: ran.append(args.emporia_command) or 0)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    if hosted == "marked":
        monkeypatch.setenv("HERMES_PLUGIN_HOST_PROCESS", "1")
    ctx = _ctx(interactive=hosted != "marked")
    refused = [name for name in sdk.plugin.cli if _run(sdk, name, ctx).status == 2]
    assert ran == [None, "status", "doctor", "notices"]
    assert len(refused) == len(sdk.plugin.cli) - 4 and {"emporia setup", "emporia update", "emporia wallet",
                                                        "emporia signer", "emporia agent", "emporia wake"} <= set(refused)
    assert _run(sdk, "emporia notices", ctx, action="on").status == 2 and len(ran) == 4


def test_a_plugin_host_passes_on_what_is_printed(sdk, monkeypatch):
    monkeypatch.setenv("HERMES_PLUGIN_HOST_PROCESS", "1")
    said: list[str] = []
    assert _run(sdk, "emporia status", _ctx(said=said)).status == 1
    assert said[0].startswith("Profile : ") and said[1].startswith("Runtime : not installed")


# -- the person-only facts: the runtime reads them from its own streams and environment --
@pytest.mark.parametrize("terminal", [True, False])
def test_the_runtime_gets_this_processs_terminal_and_the_agent_mark(sdk, monkeypatch, tmp_path, terminal):
    setup_cli = _part(sdk, "setup_cli")
    seen = {}
    monkeypatch.setenv("HERMES_SESSION_ID", "s")
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path)
    monkeypatch.setattr(setup_cli, "_has_terminal", lambda: terminal)
    monkeypatch.setattr(setup_cli.cli_terminal, "call", lambda argv, **kw: seen.update(argv=argv, **kw) or 3)
    assert _run(sdk, "emporia wallet", arg1="mainnet", arg2="--x").status == 3
    assert seen["argv"][1:] == ["-m", "emporia.cli", "wallet", "mainnet", "--x"]
    assert seen["env"][setup_cli.AGENT_MARK] == "1" and "stdout" not in seen and "stderr" not in seen
    assert seen["stdin"] is (None if terminal else subprocess.DEVNULL)


# -- Ctrl-C on the command's own thread --
def test_a_child_and_a_prompt_end_on_ctrl_c(monkeypatch):
    terminal = load_plugin_module("cli_terminal")
    sleeper = [PY, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(terminal.select, "select", lambda *_a: ([], [], []))
    for ask in (lambda: terminal.run(sleeper, capture_output=True), lambda: terminal.call(sleeper), lambda: terminal.ask("? ")):
        since = time.monotonic()
        with terminal.bound(lambda start=since: time.monotonic() - start > 0.3), pytest.raises(KeyboardInterrupt):
            ask()
        assert time.monotonic() - since < 10


def test_a_childs_output_is_passed_on_where_there_is_no_terminal(capsys):
    terminal = load_plugin_module("cli_terminal")
    said: list[str] = []
    with terminal.bound(lambda: False, said.append):
        print("first")
        code = terminal.call([PY, "-c", "import sys; print('out'); sys.stderr.write('err'); sys.exit(4)"],
                             stdin=subprocess.DEVNULL)
        got = terminal.run([PY, "-c", "print('kept')"], capture_output=True, text=True, timeout=20)
    assert code == 4 and said == ["first", "out", "err"] and got.stdout == "kept\n"
    assert capsys.readouterr().out == ""


def test_the_setup_menu_reads_ctrl_c_as_a_key_off_the_main_thread(monkeypatch):
    import io
    import termios
    import threading
    import tty
    spec = importlib.util.spec_from_file_location("emporia_setup_menu_test", PLUGIN / "setup_menu.py")
    menu = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, menu)                # a dataclass looks its module up
    spec.loader.exec_module(menu)
    modes = [0, 0, 0, termios.ISIG | termios.ICANON, 0, 0, []]
    put: list = []
    monkeypatch.setattr(menu, "available", lambda: True)
    monkeypatch.setattr(menu, "_redraw_keys", lambda *_a: iter([menu.ENTER]))
    monkeypatch.setattr(sys.stdin, "fileno", lambda: 0, raising=False)
    monkeypatch.setattr(termios, "tcgetattr", lambda _fd: list(modes))
    monkeypatch.setattr(termios, "tcsetattr", lambda _fd, _when, new: put.append(new[3] & termios.ISIG))
    monkeypatch.setattr(tty, "setcbreak", lambda _fd: None)

    def choose():
        assert menu.select("?", [menu.Item("a", "b")], out=io.StringIO()) == 0

    choose()
    assert put == [termios.ISIG]                          # the main thread: only what was there is put back
    put.clear()
    worker = threading.Thread(target=choose)
    worker.start()
    worker.join(10)
    assert put == [0, termios.ISIG]

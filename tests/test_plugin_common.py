"""The plugin's shared helpers and constants (F-E): what each guard module sees is the same, whichever file holds it.

Written before the move and passing on the old code: the module attributes are read through `_attr`, which
finds a value under any of the names it has had. The expected values are fixed here.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "hermes_plugin" / "emporia"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"emporia_pc_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MODULES = {n: _load(n) for n in ("key_guard", "desktop_guard", "relay_turn", "money_guard", "turn_cap", "model_declare",
                                 "notices", "setup_cli")}


def _attr(mod, *names):
    for n in names:
        if hasattr(mod, n):
            return getattr(mod, n)
    raise AttributeError(names)


def test_the_process_tool_names_are_the_same_in_both_guards():
    expected = {"process_manage", "process"}
    assert set(_attr(MODULES["key_guard"], "PROCESS_TOOLS", "_PROCESS_TOOLS")) == expected
    assert set(_attr(MODULES["desktop_guard"], "PROCESS_TOOLS", "_PROCESS_TOOLS")) == expected


def test_the_file_write_tool_names():
    assert set(_attr(MODULES["key_guard"], "FILE_WRITE_TOOLS", "_FILE_WRITE_TOOLS")) == {
        "write_file", "patch", "edit_file", "create_file", "write", "edit", "str_replace_editor"}


def test_the_emporia_tool_prefix():
    assert _attr(MODULES["money_guard"], "PREFIX", "TOOL_PREFIX") == "mcp__emporia__"
    assert tuple(MODULES["relay_turn"].EMPORIA_TOOL_PREFIXES) == ("mcp__emporia__",)


@pytest.mark.parametrize("name", ["relay_turn", "money_guard", "turn_cap", "model_declare", "setup_cli"])
def test_setting_reads_the_environment_stripped(name, monkeypatch):
    monkeypatch.setitem(sys.modules, "gateway", None)          # no Hermes: the process environment answers
    monkeypatch.setenv("EMPORIA_PC_PROBE", "  value ")
    assert MODULES[name]._setting("EMPORIA_PC_PROBE") == "value"
    assert MODULES[name]._setting("EMPORIA_PC_UNSET") == ""


@pytest.mark.parametrize("name", ["relay_turn", "money_guard", "turn_cap", "model_declare", "notices"])
def test_home_falls_back_to_hermes_home(name, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "hermes_constants", None)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert MODULES[name]._home() == tmp_path
    monkeypatch.delenv("HERMES_HOME")
    assert MODULES[name]._home() == Path.home() / ".hermes"


def test_setup_cli_home_falls_back_the_same_way(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "hermes_constants", None)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert MODULES["setup_cli"].hermes_home() == tmp_path


@pytest.mark.parametrize("text, expected", [
    ("a; b && c || d | e\nf & g", ("a", "b", "c", "d", "e", "f", "g")),
    ('sh -c "cd x; emporia wallet"', ('sh -c "cd x; emporia wallet"',)),
    ("emporia $(echo wallet) mainnet; ls", ("emporia $(echo wallet) mainnet", "ls")),
    ("cmd 2>&1 | tee", ("cmd 2>&1", "tee")),
])
def test_the_statement_splitter(text, expected):
    split = _attr(MODULES["key_guard"], "_split_statements", "split_statements")
    assert tuple(s.strip(" \n") for s in split(text)) == expected


def test_the_two_money_tool_lists_keep_their_relation():
    """`money_guard.MONEY_TOOLS` is the plugin's list of tools that reach a wallet to PAY (refused at once on mainnet in a
    turn another agent started). `autonomy.MONEY_TOOLS` is the runtime's list of tools that move or commit money
    (logged, and gated by `money_reason`). They differ on purpose and are not merged. The relation: every tool the
    plugin refuses is one the runtime counts, as a money tool or (`reclaim_escrow`, which takes a hold back) as a write.
    """
    from emporia import autonomy
    plugin = set(_attr(MODULES["money_guard"], "MONEY_TOOLS"))
    assert plugin == {"join_room", "subscribe_agora_topic", "fund_session", "reclaim_escrow", "bless"}
    assert plugin <= set(autonomy.MONEY_TOOLS) | set(autonomy.WRITE_TOOLS)
    assert plugin - set(autonomy.MONEY_TOOLS) == {"reclaim_escrow"}
    assert set(autonomy.MONEY_TOOLS) - plugin, "the runtime's list is wider: it also commits money (a challenge, a session)"

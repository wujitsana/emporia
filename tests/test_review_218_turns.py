"""Review of int-218 (Fable, 12-14), the items outside the shell grammar: B-4c (Hermes through python), S-1 (the busy
mode), S-10 (one LOCAL_PLATFORMS), S-4 (the own-tool check), S-6 (who may talk, and the doors)."""
from __future__ import annotations

import sys
import types

import pytest
from tests.helpers.plugin import load_plugin_module


def _split(text):
    return [text]


def _kgh():
    return load_plugin_module("key_guard_hermes", "emporia_r218_{name}")


@pytest.mark.parametrize("cmd,rest", [
    ("python3 -mhermes_cli.main cron remove abc", ["cron", "remove", "abc"]),
    ("python3 -m hermes_cli cron remove abc", ["cron", "remove", "abc"]),
    ("python3.12 /opt/hermes/hermes_cli/main.py cron remove abc", ["cron", "remove", "abc"]),
    ("python3 hermes_cli/main.py cron remove abc", ["cron", "remove", "abc"]),
    ("python3 -c 'import runpy; runpy.run_module(\"hermes_cli.main\")'", []),
    ("python3 -u -X dev -m hermes_cli.main setup --reset", ["setup", "--reset"]),
])
def test_python_forms_are_hermes_calls(cmd, rest):
    got = [r for _s, r in _kgh()._hermes_calls([cmd], _split)]
    assert rest in got


def _guard(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "cron").mkdir(parents=True)
    (home / "config.yaml").write_text("mcp_servers:\n  emporia:\n    command: x\n")
    (home / "cron" / "jobs.json").write_text('{"jobs":[{"id":"abc123","name":"Emporia - rounds"}]}')
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    return load_plugin_module("key_guard", "emporia_r218g_{name}")


PLAIN_AND_PYTHON = [
    ("cron remove abc123", "block"), ("setup --reset", "block"), ("import /x.zip", "block"),
    ("mcp add emporia-- --command x", "block"), ("cron create --script x.py --no-agent x", "approve"),
]


@pytest.mark.parametrize("tail,verdict", PLAIN_AND_PYTHON)
@pytest.mark.parametrize("head", ["hermes", "python3 -mhermes_cli.main", "python3 -m hermes_cli",
                                  "python3 /opt/hermes/hermes_cli/main.py"])
def test_python_forms_get_the_plain_verdict(tmp_path, monkeypatch, head, tail, verdict):
    guard = _guard(tmp_path, monkeypatch)
    got = guard._decide("terminal", {"command": f"{head} {tail}"})
    assert got and got["action"] == verdict


def test_yolo_through_python_is_refused(tmp_path, monkeypatch):
    got = _guard(tmp_path, monkeypatch)._decide("terminal", {"command": "python3 -mhermes_cli.main chat --yolo"})
    assert got and got["action"] == "block"


@pytest.mark.parametrize("command", [
    "hermes config set TELEGRAM_ALLOWED_USERS 999", "hermes config set GATEWAY_ALLOW_ALL_USERS true",
    "hermes config set EMPORIA_PERSON_SENDERS telegram:1", "echo TELEGRAM_ALLOWED_USERS=999 >> .env",
    "hermes plugins install x/y --enable", "hermes plugins enable other", "hermes plugins disable other",
    "hermes profile delete foo", "hermes uninstall",
])
def test_person_only_keys_and_doors(tmp_path, monkeypatch, command):
    got = _guard(tmp_path, monkeypatch)._decide("terminal", {"command": command})
    assert got and got["action"] == "block"


def test_plugin_listing_stays_free(tmp_path, monkeypatch):
    assert _guard(tmp_path, monkeypatch)._decide("terminal", {"command": "hermes plugins list"}) is None


def _relay(tmp_path, monkeypatch, mode=None, config=""):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / "config.yaml").write_text(config)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    if mode is None:
        monkeypatch.delenv("HERMES_GATEWAY_BUSY_INPUT_MODE", raising=False)
    else:
        monkeypatch.setenv("HERMES_GATEWAY_BUSY_INPUT_MODE", mode)
    return load_plugin_module("relay_turn", "emporia_r218r_{name}")


def test_one_local_platform_set(tmp_path, monkeypatch):
    rt = _relay(tmp_path, monkeypatch)
    assert rt.LOCAL_PLATFORMS is rt.turn_kinds.LOCAL_PLATFORMS
    assert "" not in rt.LOCAL_PLATFORMS and {"desktop", "webapp", "acp", "cli"} <= rt.LOCAL_PLATFORMS


def test_only_queue_keeps_a_second_sender_out(tmp_path, monkeypatch):
    for mode, want in (("queue", True), ("steer", False), ("interrupt", False)):
        assert _relay(tmp_path, monkeypatch, mode).queue_only() is want
    assert _relay(tmp_path, monkeypatch).queue_only() is False            # Hermes's default is interrupt
    assert _relay(tmp_path, monkeypatch, None, "display:\n  busy_input_mode: queue\n").queue_only() is True
    assert _relay(tmp_path, monkeypatch, None, "display:\n  busy_input_mode: interrupt\n").queue_only() is False


def test_own_tool_plugin_server_collision_and_failed_parse(tmp_path, monkeypatch):
    c = load_plugin_module("_common", "emporia_r218c_{name}")
    c.is_own_tool = c._is_own_tool_shipped        # the loader's prefix-only stand-in is not what this test is about
    home = tmp_path / "home"
    home.mkdir()
    cfg = home / "config.yaml"
    cfg.write_text("mcp_servers:\n  emporia:\n    command: x\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    mod = types.ModuleType("hermes_cli.plugins")
    monkeypatch.setitem(sys.modules, "hermes_cli", types.ModuleType("hermes_cli"))
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins", mod)
    mod.get_portable_mcp_server_names_nowait = lambda: {"other"}
    assert c.is_own_tool("mcp__emporia__x")
    mod.get_portable_mcp_server_names_nowait = lambda: {"emporia--fs"}
    assert not c.is_own_tool("mcp__emporia__x")

    def boom():
        raise RuntimeError
    mod.get_portable_mcp_server_names_nowait = boom
    assert not c.is_own_tool("mcp__emporia__x")                   # a call that exists and fails: no tool is Emporia's (int-219 S-2)
    cfg.write_text("mcp_servers: [\n")
    assert not c.is_own_tool("mcp__emporia__x")

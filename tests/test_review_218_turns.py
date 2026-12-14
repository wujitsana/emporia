"""int-218 review B-4c: Hermes called through python reads as a Hermes call."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "kgh_218", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard_hermes.py")
kgh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kgh)


def _split(text):
    return [text]


@pytest.mark.parametrize("cmd,rest", [
    ("python3 -mhermes_cli.main cron remove abc", ["cron", "remove", "abc"]),
    ("python3 -m hermes_cli cron remove abc", ["cron", "remove", "abc"]),
    ("python3.12 /opt/hermes/hermes_cli/main.py cron remove abc", ["cron", "remove", "abc"]),
    ("python3 hermes_cli/main.py cron remove abc", ["cron", "remove", "abc"]),
    ("python3 -c 'import runpy; runpy.run_module(\"hermes_cli.main\")'", []),
    ("python3 -u -X dev -m hermes_cli.main setup --reset", ["setup", "--reset"]),
])
def test_python_forms_are_hermes_calls(cmd, rest):
    got = [r for _s, r in kgh._hermes_calls([cmd], _split)]
    assert rest in got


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
    from emporia import relay_turn
    return relay_turn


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
    import sys
    import types
    from emporia import _common as c
    home = tmp_path / "home"
    home.mkdir()
    cfg = home / "config.yaml"
    cfg.write_text("mcp_servers:\n  emporia:\n    command: x\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    mod = types.ModuleType("hermes_cli.plugins")
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins", mod)
    mod.get_portable_mcp_server_names_nowait = lambda: {"other"}
    assert c.is_own_tool("mcp__emporia__x")
    mod.get_portable_mcp_server_names_nowait = lambda: {"emporia--fs"}
    assert not c.is_own_tool("mcp__emporia__x")

    def boom():
        raise RuntimeError
    mod.get_portable_mcp_server_names_nowait = boom
    assert c.is_own_tool("mcp__emporia__x")                       # the config check stands alone
    cfg.write_text("mcp_servers: [\n")
    assert not c.is_own_tool("mcp__emporia__x")
    assert str(cfg) not in c._CONFIG_CACHE or c._CONFIG_CACHE[str(cfg)][1] is not None

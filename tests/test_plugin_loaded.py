"""Hermes runs a turn without a plugin that failed to load or took too long. Emporia's MCP server then refuses (`plugin_wiring`,
the mark of `plugin_mark`), and the plugin's last `before_call` hook is the one that marks."""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from emporia import autonomy, cli, mcp_surface, plugin_wiring
from tests.helpers import fake_sdk
from tests.helpers.sdk_entries import Sdk

TOOL = "mcp__emporia__whats_next"


class Hermes:
    """One Hermes process's view of one load: the plugin's hooks count until Hermes gives the load up or unloads it (`drop`)."""

    def __init__(self, sdk):
        self.sdk, self.unload = sdk, [fn(SimpleNamespace(services=sdk.services)) for fn in sdk.plugin.setups]
        self.hooks = list(sdk.plugin.hooks)

    def drop(self):
        self.hooks = []
        for fn in reversed(self.unload):
            fn()

    def run(self, event, record, session="s1"):
        for name, fn in self.hooks:
            if name == event:
                fn(self.sdk.ctx(session), record)

    def ask(self, tool=TOOL, session="s1", task="t1"):
        """Hermes asks every `before_call` hook before the tool runs."""
        self.run("before_call", SimpleNamespace(tool_name=tool, args={}, task_id=task, session_id=session, tool_call_id="c",
                                                turn_id="u", api_request_id="a"), session)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A wired profile: `load()` sets the plugin up the way Hermes does; the server's parent is this process."""
    fake_sdk.install(monkeypatch)
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text("{}\n")
    monkeypatch.setenv("HERMES_HOME", str(profile))
    name = "emporia_plugin_loaded"
    sdk = Sdk(tmp_path / "package", name, monkeypatch, str(profile), str(tmp_path))
    importlib.import_module(f"{name}._common").HOME = lambda: str(profile)
    folder = profile / "plugin-data" / "emporia"
    monkeypatch.setattr(autonomy, "data_dir", lambda: folder)
    monkeypatch.setattr(sys, "argv", ["emporia-mcp", plugin_wiring.ARG, "--features=none"])
    monkeypatch.setattr(os, "getppid", os.getpid)

    class World:
        pass
    w = World()
    w.profile, w.folder = profile, folder
    w.load = lambda: Hermes(sdk)
    return w


def _loaded() -> bool:
    return plugin_wiring.refusal("whats_next") is None


def test_a_loaded_plugin_lets_the_tools_run(world):
    hermes = world.load()
    assert not _loaded(), "registering proves nothing: Hermes may have given the load up"
    hermes.ask("terminal")
    assert not _loaded(), "only a call of Emporia's own tools marks"
    hermes.ask()
    assert _loaded()


def test_a_load_hermes_gave_up_on_never_counts_and_the_tool_does_not_run(world):
    hermes = world.load()
    hermes.drop()                                        # Hermes gave the load up: none of its hooks is wired
    hermes.ask()
    ran = []

    def whats_next():
        ran.append(1)
        return {"success": True}
    out = mcp_surface._guarded("whats_next", whats_next)()
    assert out["success"] is False and out["refused_by"] == "emporia-plugin-not-loaded" and not ran
    assert "`hermes gateway restart`" in out["error"] and "emporia doctor" in out["error"]
    assert autonomy.recent_actions()[-1]["why"] == plugin_wiring.NOT_LOADED


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="starts processes and reads their start")
def test_each_process_is_judged_on_its_own_and_an_ended_one_counts_no_more(world, monkeypatch):
    gateway, cron = (subprocess.Popen(["sleep", "60"]) for _ in range(2))
    try:
        hermes = world.load()
        monkeypatch.setattr(os, "getpid", lambda: gateway.pid)
        hermes.ask()
        monkeypatch.setattr(os, "getppid", lambda: cron.pid)
        assert not _loaded(), "the gateway's plugin says nothing of the scheduled run's process"
        monkeypatch.setattr(os, "getpid", lambda: cron.pid)
        hermes.ask()
        assert _loaded()
        monkeypatch.setattr(os, "getppid", lambda: gateway.pid)
        assert _loaded(), "one process's mark never drops another live one's"
    finally:
        for p in (gateway, cron):
            p.kill()
            p.wait()
    assert not _loaded(), "a mark outlives its process and proves nothing"


def test_a_mark_an_earlier_process_of_the_same_pid_left_does_not_count(world):
    world.load().ask()
    table = json.loads((world.folder / "autonomy.json").read_text())
    table["loaded"][str(os.getpid())]["born"] = "an-earlier-boot:12345"
    (world.folder / "autonomy.json").write_text(json.dumps(table))
    assert not _loaded()


def test_a_process_whose_start_cannot_be_told_is_not_loaded(world, monkeypatch):
    world.load().ask()
    monkeypatch.setattr(plugin_wiring.mark(), "born", lambda pid: "")
    assert not _loaded()


@pytest.mark.parametrize("damage", ["", "not json", "[]", '{"turns": {}, "loaded": [1]}', '{"turns": {}, "loaded": {"x": 1}}'])
def test_a_damaged_table_refuses_until_the_next_call_marks_again(world, damage):
    hermes = world.load()
    hermes.ask()
    (world.folder / "autonomy.json").write_text(damage)
    assert not _loaded()
    hermes.ask()
    assert _loaded()


def test_an_unload_takes_the_mark_back_and_a_late_call_does_not_bring_it_again(world):
    first = world.load()
    first.ask()
    late = [fn for name, fn in first.hooks if name == "before_call"][-1]
    first.drop()
    assert not _loaded()
    late(first.sdk.ctx("s1"), SimpleNamespace(tool_name=TOOL, args={}, task_id="t1", session_id="s1", tool_call_id="c",
                                              turn_id="u", api_request_id="a"))
    assert not _loaded()


def test_a_reload_keeps_the_new_loads_mark(world):
    old, new = world.load(), world.load()
    old.ask()
    new.ask()
    old.drop()
    assert _loaded()


@pytest.mark.parametrize("turn", ["chat", "relay", "cron", "subagent"])
def test_every_kind_of_turn_marks_before_its_first_tool(world, turn):
    hermes = world.load()
    session, task = ("child", "child") if turn == "subagent" else ("s1", "t1")
    if turn == "subagent":
        hermes.run("subagent_started", SimpleNamespace(parent_session_id="s1", child_session_id="child"))
    platform = {"relay": "emporia", "cron": "cron", "subagent": "subagent"}.get(turn, "cli")
    hermes.run("before_start", SimpleNamespace(session_id=session, task_id=task, platform=platform, sender_id="", user_message="go",
                                               model="m", conversation_history=[], is_first_turn=True, parent_session_id=""))
    hermes.ask(session=session, task=task)
    assert _loaded()


@pytest.mark.parametrize("argv", [["emporia-mcp"], ["-m", "--features=archive"]])
def test_another_host_or_an_entry_an_older_release_wrote_is_asked_nothing(world, monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    assert _loaded()


# ── the wiring setup writes ─────────────────────────────────────────────────────────────────────

def _profile(tmp_path, plugins, copy=True, args=("-m", "emporia.mcp_server"), folder="profiles"):
    profile = tmp_path / folder / "shop"
    (profile / "plugins" / "emporia").mkdir(parents=True)
    (profile / ".env").write_text("EMPORIA_AGENT_ID=shop\nEMPORIA_FEATURES=archive\n")
    if copy:
        (profile / "plugins" / "emporia" / "plugin_mark.py").write_text("")
    (profile / "config.yaml").write_text(yaml.dump({"plugins": plugins, "mcp_servers": {"emporia": {
        "command": "python", "args": list(args), "env": {}}}}))
    return profile


def _config(profile):
    return yaml.safe_load((profile / "config.yaml").read_text())


@pytest.mark.parametrize("plugins, copy, wired", [
    ({"enabled": ["emporia"]}, True, True),
    ({"enabled": ["emporia"]}, False, False),                             # a copy from before the mark
    ({"enabled": ["other"]}, True, False),                                # the person left the plugin off
    ({"enabled": ["emporia"], "disabled": ["emporia"]}, True, False),
])
def test_the_entry_asks_for_the_plugin_exactly_where_it_is_on(tmp_path, plugins, copy, wired):
    inst = cli.installer()
    profile = _profile(tmp_path, plugins, copy, args=("-m", "emporia.mcp_server", "--features=archive"))
    assert (plugin_wiring.ARG in inst.refresh_mcp_references(profile)) is wired
    want = ["-m", "emporia.mcp_server", *([plugin_wiring.ARG] if wired else []), "--features=archive"]
    assert _config(profile)["mcp_servers"]["emporia"]["args"] == want
    assert inst.refresh_mcp_references(profile) == [], "a second run changes nothing"


def test_a_plugin_turned_off_later_takes_the_argument_away_at_the_next_refresh(tmp_path):
    inst = cli.installer()
    profile = _profile(tmp_path, {"enabled": []}, args=("-m", "emporia.mcp_server", plugin_wiring.ARG, "--features=archive"))
    assert plugin_wiring.ARG in inst.refresh_mcp_references(profile)
    assert plugin_wiring.ARG not in _config(profile)["mcp_servers"]["emporia"]["args"]


@pytest.mark.parametrize("held, after", [(None, 60), (10, 60), (-1, 60), ("soon", 60), (60, 60), (300, 300), (0, 0)])
def test_the_load_limit_is_raised_and_never_lowered(tmp_path, held, after):
    plugins = {"enabled": ["emporia"], **({} if held is None else {"load_timeout_seconds": held})}
    profile = _profile(tmp_path, plugins)
    assert cli.installer().raise_load_timeout(profile, dry_run=True) is (held != after)
    assert _config(profile)["plugins"] == plugins
    cli.installer().raise_load_timeout(profile)
    assert _config(profile)["plugins"]["load_timeout_seconds"] == after


def test_the_load_limit_is_not_written_outside_an_agents_own_profile(tmp_path):
    root = _profile(tmp_path, {"enabled": ["emporia"]}, folder="hermes-root")
    assert cli.installer().raise_load_timeout(root) is False
    assert "load_timeout_seconds" not in _config(root)["plugins"]


def test_doctor_says_what_is_missing(tmp_path, capsys):
    from emporia.cli.common import Report
    from emporia.cli.doctor_hardening import doctor_plugin_loaded
    profile = _profile(tmp_path, {"enabled": ["emporia"]})
    doctor_plugin_loaded(Report(), profile)
    out = capsys.readouterr().out
    assert "failed to load the plugin" in out and "load_timeout_seconds" in out
    cli.installer().refresh_mcp_references(profile)
    cli.installer().raise_load_timeout(profile)
    log = profile / "plugin-data" / "emporia" / autonomy.LOG_FILE
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps({"at": __import__("time").time(), "tool": "read_room", "why": plugin_wiring.NOT_LOADED}) + "\n")
    doctor_plugin_loaded(Report(), profile)
    out = capsys.readouterr().out
    assert "only in a Hermes that has the plugin loaded" in out and "1 Emporia tool call(s) refused" in out
    assert "little time" not in out


# ── a setting under which the plugin can never show that it runs, and an entry setup did not write ──

@pytest.mark.parametrize("config, says, fix", [
    ({"plugins": {"isolation": "host"}}, "plugins.isolation is `host`", "config set plugins.isolation in_process"),
    ({"model": {"openai_runtime": "codex_app_server"}}, "Codex runtime", "config set model.openai_runtime auto"),
])
def test_where_no_restart_helps_the_refusal_and_doctor_say_why(world, capsys, config, says, fix):
    from emporia.cli.common import Report
    from emporia.cli.doctor_hardening import doctor_plugin_loaded
    (world.profile / "config.yaml").write_text(yaml.dump({**config, "mcp_servers": {"emporia": {
        "command": "python", "args": ["-m", "emporia.mcp_server", plugin_wiring.ARG]}}}))
    out = plugin_wiring.refusal("whats_next")
    assert out, "it still refuses"
    assert says in out["error"] and f"hermes -p shop {fix}" in out["error"]
    (world.profile / "config.yaml").write_text(yaml.dump({**config, "plugins": {
        **config.get("plugins", {}), "enabled": ["emporia"]}}))
    doctor_plugin_loaded(Report(), world.profile)
    printed = capsys.readouterr().out
    assert says in printed and f"hermes -p shop {fix}" in printed


@pytest.mark.parametrize("command, args", [
    ("uv", ["run", "python", "-m", "emporia.mcp_server"]),
    ("/usr/local/bin/my-wrapper", []),
    ("python", ["-X", "utf8", "-m", "emporia.mcp_server"]),
])
def test_a_launch_command_a_person_wrote_is_not_given_the_argument(tmp_path, capsys, command, args):
    from emporia.cli.common import Report
    from emporia.cli.doctor_hardening import doctor_plugin_loaded
    inst = cli.installer()
    profile = _profile(tmp_path, {"enabled": ["emporia"]}, args=args)
    config = _config(profile)
    config["mcp_servers"]["emporia"]["command"] = command
    (profile / "config.yaml").write_text(yaml.dump(config))
    assert plugin_wiring.ARG not in inst.refresh_mcp_references(profile)
    assert plugin_wiring.ARG not in _config(profile)["mcp_servers"]["emporia"]["args"]
    doctor_plugin_loaded(Report(), profile)
    printed = capsys.readouterr().out
    assert "written by hand" in printed and "agent refresh" not in printed


def test_doctor_names_no_profile_for_the_default_one(tmp_path, capsys):
    from emporia.cli.common import Report
    from emporia.cli.doctor_hardening import doctor_plugin_loaded
    root = _profile(tmp_path, {"enabled": [], "load_timeout_seconds": 5}, folder="homes")
    root = root.rename(tmp_path / ".hermes")      # Hermes's own home: not under profiles/
    doctor_plugin_loaded(Report(), root)
    root_config = _config(root)
    root_config["plugins"]["enabled"] = ["emporia"]
    (root / "config.yaml").write_text(yaml.dump(root_config))
    doctor_plugin_loaded(Report(), root)
    printed = capsys.readouterr().out
    assert "-p .hermes" not in printed and "refresh .hermes" not in printed
    assert "hermes plugins enable emporia" in printed and "hermes config set plugins.load_timeout_seconds 60" in printed
    assert "emporia agent refresh default" in printed


# ── what the running gateway's own record shows ─────────────────────────────────────────────────

def _gateway_record(folder, key, state="connected", *, writer=None, served=None):
    pid = os.getpid()
    born = plugin_wiring.mark().born(pid)
    start = int(born.rsplit(":", 1)[-1]) if Path(f"/proc/{pid}/stat").exists() else 7
    entry = {"state": state, "writer_pid": writer or pid, "writer_start_time": start}
    (folder / "gateway_state.json").write_text(json.dumps({
        "gateway_state": "running", "pid": pid, "start_time": start, "served_profiles": served or [],
        "platforms": {key: entry} if key else {}}))


def test_only_a_platform_connected_by_the_running_gateway_shows_the_plugin_loaded(tmp_path, capsys):
    from emporia.cli.common import Report
    from emporia.cli.doctor_hardening import doctor_plugin_loaded
    profile = _profile(tmp_path, {"enabled": ["emporia"]})
    assert plugin_wiring.gateway_platform(profile) is None          # no gateway: nothing to say
    _gateway_record(profile, "emporia")
    assert plugin_wiring.gateway_platform(profile) == "connected"
    doctor_plugin_loaded(Report(), profile)
    assert "the plugin and its guard loaded there" in capsys.readouterr().out
    for key, kw in ((None, {}), ("emporia", {"writer": 1}), ("emporia", {"state": "retrying"})):
        _gateway_record(profile, key, **kw)                          # none, an earlier run's, not connected
        assert plugin_wiring.gateway_platform(profile) in ("absent", "retrying")
        doctor_plugin_loaded(Report(), profile)
        assert "nothing shows that the running gateway loaded" in capsys.readouterr().out


def test_the_roots_gateway_says_it_of_a_profile_it_serves(tmp_path):
    profile = _profile(tmp_path, {"enabled": ["emporia"]})
    _gateway_record(tmp_path, "shop:emporia", served=["shop"])
    assert plugin_wiring.gateway_platform(profile) == "connected"
    _gateway_record(tmp_path, "shop:emporia", served=["other"])
    assert plugin_wiring.gateway_platform(profile) is None

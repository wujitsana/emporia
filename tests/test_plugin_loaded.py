"""Hermes runs a turn without a plugin that failed to load or took too long. Emporia's MCP server then refuses (`plugin_wiring`,
the mark of `plugin_mark`), and `register()` stays short: guards first, nothing of Hermes's gateway imported."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

from emporia import autonomy, cli, mcp_surface, plugin_wiring

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
TOOL = "mcp__emporia__whats_next"


class Hermes:
    """One Hermes process's view of one load: what is registered counts until Hermes gives the load up (`drop`), and what a
    load that was given up registers later is ignored, as `run_with_load_deadline` does."""

    def __init__(self, slow_at_platform: bool = False):
        self.hooks, self.unload, self.dropped, self.slow = [], [], False, slow_at_platform

    def register_hook(self, name, fn):
        if not self.dropped:
            self.hooks.append((name, fn))

    def on_unload(self, fn):
        if not self.dropped:
            self.unload.append(fn)

    def register_platform(self, **_kw):
        if self.slow:
            self.drop()

    def __getattr__(self, name):
        if name.startswith("register_"):
            return lambda *a, **k: None
        raise AttributeError(name)

    def drop(self):
        self.dropped, self.hooks = True, []
        for fn in reversed(self.unload):
            fn()

    def ask(self, tool=TOOL, **kw):
        """Hermes asks every `pre_tool_call` hook before the tool runs."""
        for name, fn in self.hooks:
            if name == "pre_tool_call":
                fn(tool_name=tool, args={}, **{"session_id": "s1", "task_id": "t1", **kw})


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A wired profile: `load()` loads the plugin the way Hermes does; the server's parent is this process."""
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text("{}\n")
    name = "emporia_plugin_loaded"
    spec = importlib.util.spec_from_file_location(name, PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)])
    package = importlib.util.module_from_spec(spec)
    for key in [k for k in sys.modules if k.split(".")[0] == name]:
        del sys.modules[key]
    monkeypatch.setitem(sys.modules, name, package)
    spec.loader.exec_module(package)
    importlib.import_module(f"{name}._common").HOME = lambda: str(profile)
    folder = profile / "plugin-data" / "emporia"
    monkeypatch.setattr(autonomy, "data_dir", lambda: folder)
    monkeypatch.setattr(sys, "argv", ["emporia-mcp", plugin_wiring.ARG, "--features=none"])
    monkeypatch.setattr(os, "getppid", os.getpid)

    class World:
        pass
    w = World()
    w.profile, w.folder = profile, folder

    def load(**kw):
        hermes = Hermes(**kw)
        package.register(hermes)
        return hermes
    w.load = load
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
    hermes = world.load(slow_at_platform=True)          # register() goes on to its end in the abandoned thread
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
    late = [fn for name, fn in first.hooks if name == "pre_tool_call"][-1]
    first.drop()
    assert not _loaded()
    late(tool_name=TOOL)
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
    sid = {"session_id": "child", "task_id": "child"} if turn == "subagent" else {}
    for name, fn in hermes.hooks:
        if name == "subagent_start" and turn == "subagent":
            fn(parent_session_id="s1", child_session_id="child")
        elif name == "pre_llm_call":
            fn(platform={"relay": "emporia", "cron": "cron", "subagent": "subagent"}.get(turn, "cli"), user_message="go",
               **{"session_id": "s1", "task_id": "t1", **sid})
    hermes.ask(**sid)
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


# ── the root cause: what register() imports ─────────────────────────────────────────────────────

PROBE = textwrap.dedent('''
    import importlib.util, json, sys
    asked, log = [], []
    class Watch:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] == "gateway":
                asked.append(name)
            return None
    sys.meta_path.insert(0, Watch())
    class Ctx:
        def __getattr__(self, name):
            if name.startswith("register_") or name == "on_unload":
                return lambda *a, **k: log.append([name, a[0] if name == "register_hook" else "", list(asked)])
            raise AttributeError(name)
    spec = importlib.util.spec_from_file_location("emporia_probe", sys.argv[1] + "/__init__.py", submodule_search_locations=[sys.argv[1]])
    mod = importlib.util.module_from_spec(spec); sys.modules["emporia_probe"] = mod
    spec.loader.exec_module(mod)
    mod.register(Ctx())
    print(json.dumps({"asked": asked, "log": log}))
''')


def test_register_imports_nothing_of_hermess_gateway_and_registers_the_guards_first(tmp_path):
    out = subprocess.run([sys.executable, "-c", PROBE, str(PLUGIN)], capture_output=True, text=True, timeout=60, cwd=tmp_path,
                         env={**os.environ, "HERMES_HOME": str(tmp_path)})
    assert out.returncode == 0, out.stderr[-2000:]
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["asked"] == [], "register() runs before every turn may start: import Hermes's gateway where it is used"
    names = [row[0] for row in got["log"]]
    first_other = next(i for i, n in enumerate(names) if n != "register_hook")
    assert first_other == names.count("register_hook") - 1, "every guard's hook before anything else"
    assert got["log"][-1][:2] == ["register_hook", "pre_tool_call"], "and the mark's last of all"


def test_a_platform_hermes_does_not_take_leaves_the_guards_on_and_says_so(world, caplog, monkeypatch):
    def refuse(self, **_kw):
        raise ImportError("no such name")
    monkeypatch.setattr(Hermes, "register_platform", refuse)
    hermes = world.load()
    hermes.ask()
    assert _loaded() and len([n for n, _ in hermes.hooks if n == "pre_tool_call"]) > 3
    assert "messages from Emporia will not reach this agent" in caplog.text


def test_an_adapter_that_does_not_load_says_what_is_gone_and_what_stays(world, monkeypatch):
    monkeypatch.setitem(sys.modules, "gateway", None)
    world.load()
    entry = sys.modules["emporia_plugin_loaded.platform_entry"]
    with pytest.raises(RuntimeError, match="will not reach this agent.*The key guard and the turn rules are on"):
        entry.build_adapter(None)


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

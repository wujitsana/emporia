"""After `emporia update` with the gateway running and a chat open: the bridge follows the `runtime` link with no
notice lost or shown twice, and the words and checks around the update say what is true."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

swap = load_plugin_module("runtime_swap", "emporia_runtime_swap_follow")
setup_cli = load_plugin_module("setup_cli", "emporia_setup_cli_follow")
HERMES_PYTHON = Path("/opt/hermes/.venv/bin/python")


def _runtime(root: Path, name: str) -> Path:
    python = root / name / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("")
    return root / name


def _point(root: Path, name: str) -> None:
    (root / "new").symlink_to(name)
    os.replace(root / "new", root / "runtime")


@pytest.fixture
def root(tmp_path):
    for name in ("runtime-a", "runtime-b", "runtime-c"):
        _runtime(tmp_path, name)
    _point(tmp_path, "runtime-a")
    return tmp_path


def _watch(root, moves):
    """What `until_moved` answers, started on the current runtime, while `moves` change the link."""
    python = root / "runtime" / ".venv" / "bin" / "python"

    async def run():
        task = asyncio.ensure_future(swap.until_moved(python, swap.folder_of(python), 0.02))
        for move in moves:
            move()
            await asyncio.sleep(0.1)
        done = task.done()
        task.cancel()
        return Path(task.result()).name if done else ""
    return asyncio.run(run())


def test_a_moved_link_is_followed(root):
    assert _watch(root, [lambda: _point(root, "runtime-b")]) == "runtime-b"


def test_a_link_missing_or_naming_no_interpreter_moves_nothing(root):
    (root / "runtime-empty").mkdir()
    assert _watch(root, [(root / "runtime").unlink, lambda: _point(root, "runtime-empty")]) == ""
    assert _watch(root, [(root / "runtime").unlink, lambda: _point(root, "runtime-empty"),
                         lambda: _point(root, "runtime-empty")]) == ""


_BRIDGE = '''
import json, os, sys
home = sys.argv[1]
gen = os.path.basename(os.path.realpath(home + "/runtime"))
open(home + "/starts", "a").write(gen + "\\n")
sys.stdin.readline()
try:
    marked = open(home + "/marked").read().split()
except OSError:
    marked = []
for i in (1, 2, 3):
    if f"r{i}" not in marked and (i < 3 or gen != "runtime-a"):
        print(json.dumps({"v": 1, "id": f"m{i}", "receipt": f"r{i}", "judged": True, "sender": "bob",
                          "frame_type": "dm_received", "topic": f"dm:{i}", "text": f"t{i}"}), flush=True)
for line in sys.stdin:
    open(home + "/marked", "a").write("".join(r + "\\n" for r in json.loads(line).get("handed", [])))
'''


def test_the_adapter_restarts_its_bridge_on_the_new_runtime_and_shows_each_notice_once(root):
    """The link moves while a hand-over is under way, then again while a turn is live (Hermes's own classes)."""
    if not HERMES_PYTHON.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    (root / "bridge.py").write_text(_BRIDGE)
    probe = f"""
import asyncio, importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name): return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform import adapter, bridge_feed, turn_flight
root = {str(root)!r}
bridge_feed.RUNTIME_CHECK_S = 0.1
def point(name):
    os.symlink(name, root + "/new"); os.replace(root + "/new", root + "/runtime")
def lines(name):
    try:
        return open(root + "/" + name).read().split()
    except OSError:
        return []
async def until(ready):
    for _ in range(300):
        if ready():
            return
        await asyncio.sleep(0.05)
    raise AssertionError((lines("starts"), lines("marked"), got))
got = []
async def main():
    a = adapter.EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "http://r.test", "agent_id": "alice",
                               "wake": "open", "python": root + "/runtime/.venv/bin/python"}}))
    link = a.link
    link.profile_home, link.wake_mode, link.python = root + "/profile", "open", root + "/runtime/.venv/bin/python"
    link._bridge_argv = lambda: [sys.executable, root + "/bridge.py", root]
    live = [False]
    link._hold._live = lambda: live[0]
    link._hold._grace = 0
    async def capture(ev):
        if ev.text == "t1":
            point("runtime-b")                  # the link moves in the middle of this hand-over
            await asyncio.sleep(0.6)
            live[0] = True
        got.append(ev.text)
        turn_flight.started(ev.text)          # a model turn begins with it: the notice is handed over
    a.handle_message = capture; a._message_handler = capture
    link._run_task = asyncio.create_task(link._feed.run())
    await until(lambda: lines("starts") == ["runtime-a", "runtime-b"] and "r1" in lines("marked") and link._hold.pending == 2)
    point("runtime-c")                          # and again, with a turn live and two notices held
    await until(lambda: len(lines("starts")) == 3)
    await asyncio.sleep(0.5)
    held = link._hold.pending
    live[0] = False
    await until(lambda: {{"r2", "r3"}} <= set(lines("marked")))
    await a.disconnect()
    print(json.dumps([held, got, lines("starts")]))
asyncio.run(main())
"""
    out = subprocess.run([str(HERMES_PYTHON), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=90,
                         env={**os.environ, "HERMES_HOME": str(root / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-3000:]
    held, got, starts = json.loads(out.stdout.strip().splitlines()[-1])
    assert starts == ["runtime-a", "runtime-b", "runtime-c"]
    assert held == 2 and sorted(got) == ["t1", "t2", "t3"], "none lost, none twice"


def test_doctor_names_a_process_left_on_an_older_runtime(root, monkeypatch):
    monkeypatch.setattr(setup_cli, "from_catalog", lambda r: True)
    monkeypatch.setattr(setup_cli.runtime_swap, "in_use", lambda folder: folder.name == "runtime-b")
    line = setup_cli._older_runtime_notice(root / "runtime")
    assert "runtime-b" in line and "not runtime-a" in line and "`hermes gateway restart`" in line
    monkeypatch.setattr(setup_cli.runtime_swap, "in_use", lambda folder: folder.name == "runtime-a")
    assert setup_cli._older_runtime_notice(root / "runtime") == ""


def test_a_delete_the_person_cancelled_is_not_called_removed(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli.shutil, "which", lambda name: "/x/hermes")
    monkeypatch.setattr(setup_cli, "_has_agent", lambda name: False)
    monkeypatch.setattr(setup_cli, "_has_terminal", lambda: True)
    monkeypatch.setattr(setup_cli, "_child_env", lambda: {})
    monkeypatch.setattr(setup_cli.subprocess, "run", lambda argv, **kw: argparse.Namespace(returncode=0))
    for there, word in ((True, "not finished"), (False, "Removed the profile shop")):
        monkeypatch.setattr(setup_cli, "_profile_exists", lambda name, there=there: there)
        setup_cli._remove_profile("shop")
        out = capsys.readouterr().out
        assert word in out and ("Removed" in out) is not there


@pytest.mark.parametrize("build,asked", [("a" * 8, False), ("b" * 8, True), ("", True)])
def test_update_asks_for_a_relay_restart_only_when_the_relay_is_not_on_it(monkeypatch, capsys, tmp_path, build, asked):
    sha = "a" * 40
    states = iter([("old", "old"), (sha, sha), (sha, sha)])
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path / "runtime")
    monkeypatch.setattr(setup_cli, "from_catalog", lambda r: True)
    monkeypatch.setattr(setup_cli, "_state", lambda r: next(states))
    monkeypatch.setattr(setup_cli, "install_runtime", lambda target=None: tmp_path / "runtime")
    monkeypatch.setattr(setup_cli, "source", lambda: {"sha": sha})
    monkeypatch.setattr(setup_cli.runtime_swap, "notice", lambda state: "")
    monkeypatch.setattr(setup_cli, "_profiles_running", lambda r: ["shop"])
    monkeypatch.setattr(setup_cli, "_relay_is_local", lambda: True)
    monkeypatch.setattr(setup_cli, "_relay_build", lambda url: build)
    assert setup_cli.cmd_update(argparse.Namespace(rollback=False)) == 0
    out = capsys.readouterr().out
    assert ("relay restart" in out) is asked and ("  2. Restart the gateway once" in out) is asked
    assert out.count("hermes gateway restart") == 1

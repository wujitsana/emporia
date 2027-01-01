"""An unattended plugin update (Hermes 1.0.4 applies a catalog re-pin by itself, once a day) lands while an agent is mid-game.
Hermes reloads the plugin: this folder's modules are imported again (this module's memory is empty), the platform adapter is
rebuilt (the bridge stops and starts), and the new plugin may sit on a runtime that has not moved.

* a turn that runs through the reload keeps its limits (the turn table file is the memory that survives);
* a notice the old adapter still held for a live turn reaches the new one (the relay already has it marked read);
  a move whose clock ran out meanwhile is dropped, and a file is taken once;
* a command the older runtime does not know says why it failed, and the way out.
Fakes only: no Hermes process, no model, no relay (the adapter rows run Hermes's own classes in Hermes's Python, and skip
where it is absent)."""
from __future__ import annotations

import json
import os
import subprocess
import time
import types
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

rt = load_plugin_module("relay_turn", "emporia_relay_turn_mg")
setup_cli = load_plugin_module("setup_cli", "emporia_setup_cli_mg")

SESSION = "20261214_101500_abc123"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for table in (rt._origin, rt._kind, rt._halted, rt._stamped, rt._ended, rt._looked, rt._unknown_children):
        table.clear()
    monkeypatch.setattr(rt, "_home", lambda: tmp_path)
    monkeypatch.setattr(rt, "_setting", lambda name: "")
    return tmp_path


def _write(home, turns):
    folder = home / "plugin-data" / "emporia"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "autonomy.json").write_text(json.dumps({"turns": turns}))


def _terminal(session=SESSION):
    return rt.pre_tool_call(tool_name="terminal", args={"command": "ls /tmp"}, session_id=session, task_id=session)


def _entry(origin, age=5, **more):
    return {"origin": origin, "sender": origin, "at": time.time() - age, "writes": 0, "new_dms": [], **more}


# -- a turn in flight keeps its limits through a reload ---------------------------------------------------------------------
def test_an_unknown_session_with_no_entry_is_as_it_was(home):
    assert _terminal() is None                                      # a CLI session this module never saw: Hermes's own rules


@pytest.mark.parametrize("origin,more", [("relay", {}), ("rounds", {}), ("rounds", {"kind": "cron"}), ("rounds", {"kind": "own"}),
                                         ("guest", {})])
def test_a_live_unattended_entry_is_taken_up_again_after_a_reload(home, origin, more):
    _write(home, {SESSION: _entry(origin, **more)})                 # written by the module that was reloaded away
    out = _terminal()
    if origin == "guest" or more.get("kind") == "cron":
        assert out is None                                          # a guest's or an unmarked job's tools stay Hermes's own (its payments and settings are held)
        assert rt._kind[SESSION] == (more.get("kind") or origin)
    else:
        assert out and out["action"] == "block"                     # Emporia's own tools only
        assert rt._kind[SESSION] == (more.get("kind") or origin)


def test_a_persons_entry_is_never_taken_up(home):
    _write(home, {SESSION: _entry("person")})
    assert _terminal() is None and SESSION not in rt._kind
    assert not rt.person_turn(SESSION, SESSION)                    # unknown stays the closed way: no question is put


def test_an_old_entry_is_not_taken_up(home):
    _write(home, {SESSION: _entry("relay", age=rt.TURN_TTL + 5)})
    assert _terminal() is None


def test_a_session_that_ended_here_is_not_revived_by_a_stale_entry(home):
    _write(home, {SESSION: _entry("relay")})
    rt._end_turn(SESSION)
    _write(home, {SESSION: _entry("relay")})                        # an entry a late writer left behind
    assert _terminal() is None


def test_the_table_is_asked_once_in_a_while_not_at_every_call(home, monkeypatch):
    reads = []
    real = rt.turn_table.read
    monkeypatch.setattr(rt.turn_table, "read", lambda folder, *a, **k: reads.append(1) or real(folder, *a, **k))
    for _ in range(5):
        _terminal("some-cli-session")
    assert len(reads) == 1


def test_autonomous_kind_sees_the_recovered_turn_for_the_payment_guard(home):
    _write(home, {SESSION: _entry("relay")})
    assert rt.autonomous_kind(SESSION, SESSION) == "relay"


# -- a plugin that moved ahead of its runtime ---------------------------------------------------------------------------------
def test_a_failed_command_on_a_runtime_behind_the_plugin_says_so(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "runtime", lambda: Path("/rt"))
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: 2)
    monkeypatch.setattr(setup_cli, "_stale_notice", lambda: "Emporia's plugin moved to 2.1.3 (abc): run `hermes emporia update`.")
    code = setup_cli.cmd_passthrough(types.SimpleNamespace(emporia_command="rounds", cli_args=["on"]))
    out = capsys.readouterr().out
    assert code == 2 and "older than the plugin" in out and "hermes emporia update" in out


def test_a_command_that_worked_or_a_current_runtime_adds_nothing(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "runtime", lambda: Path("/rt"))
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: 0)
    monkeypatch.setattr(setup_cli, "_stale_notice", lambda: "moved")
    assert setup_cli.cmd_passthrough(types.SimpleNamespace(emporia_command="rounds", cli_args=[])) == 0
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: 2)
    monkeypatch.setattr(setup_cli, "_stale_notice", lambda: "")
    assert setup_cli.cmd_passthrough(types.SimpleNamespace(emporia_command="rounds", cli_args=[])) == 2
    assert capsys.readouterr().out == ""


# -- the adapter keeps what it holds for the one that replaces it (Hermes's own classes, in Hermes's Python) ------------------
def test_held_notices_pass_to_the_next_adapter_and_a_spent_clock_does_not(tmp_path):
    hermes_python = Path("/opt/hermes/.venv/bin/python")
    if not hermes_python.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    home = tmp_path / "profile"
    folder = home / "plugin-data" / "emporia"
    folder.mkdir(parents=True)
    (folder / "autonomy.json").write_text(json.dumps({"turns": {"s1": {"origin": "relay", "at": 4102444800.0}}}))   # live "forever"
    probe = f"""
import asyncio, importlib.util, json, sys, time
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name):
        return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform.adapter import EmporiaAdapter
def build():
    a = EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "http://r.test", "agent_id": "alice", "wake": "open"}}))
    a.link.profile_home = {str(home)!r}
    a.got = []
    async def capture(ev): a.got.append(ev.text)
    a.handle_message = capture; a._message_handler = capture
    return a
async def main():
    old = build()
    n = {{"sender": "bob", "frame_type": "your_turn", "topic": "session:g1", "clock_left_s": 120}}
    await old.link._dispatch({{**n, "id": "m1", "text": "your move"}})
    await old.link._dispatch({{"id": "m2", "sender": "bob", "frame_type": "dm", "topic": "dm:b", "text": "hello"}})
    held_before = old.link._hold.pending
    await old.disconnect()
    path = old.link._data_path("held-notices.json")
    saved = json.loads(path.read_text()) if path.is_file() else None
    new = build()
    from gateway.platforms.helpers import carry_inbound_dedup
    carry_inbound_dedup(old, new)       # what Hermes does as it rebuilds a failed adapter: the ids the old one saw, the held ones too
    await new.link._restore_held()
    again = build()
    await again.link._restore_held()
    # a clock that ran out while no adapter ran, and a plain notice that sat too long
    path.write_text(json.dumps({{"saved_at": time.time() - 200, "items": [
        {{"notice": {{**n, "id": "x1", "text": "late", "clock_left_s": 100}}, "waited_s": 1.0}},
        {{"notice": {{**n, "id": "x2", "text": "ok", "clock_left_s": 400}}, "waited_s": 1.0}},
        {{"notice": {{"id": "x3", "sender": "bob", "frame_type": "dm", "topic": "dm:c", "text": "stale"}}, "waited_s": {{HELD}}}}]}}))
    taken = [(x["id"], x.get("clock_left_s")) for x in new.link._take_held()]
    print(json.dumps([held_before, len(saved["items"]) if saved else None, new.link._hold.pending, again.link._hold.pending, taken,
                      path.is_file()]))
asyncio.run(main())
""".replace("{HELD}", "700")
    out = subprocess.run([str(hermes_python), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-2000:]
    before, saved, restored, second, taken, left_over = json.loads(out.stdout.strip().splitlines()[-1])
    assert before == 2 and saved == 2, "both notices were held behind the live turn and kept"
    assert restored == 2, "the next adapter offers them again (still behind the live turn)"
    assert second == 0, "the file is taken once"
    assert [t[0] for t in taken] == ["x2"], "the spent clock and the notice that sat too long are dropped"
    assert 150 < taken[0][1] <= 200, "the time the file sat is taken off the clock"
    assert left_over is False

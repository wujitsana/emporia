"""Where a call runs under `hermes_sdk`: the folder the plugin tracks (`folder_track.SdkFolders`) and pins on the call
(`folder_pin`), and what the guard reads of a call left relative (`guard_reach`)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import test_key_guard_shape as shape
from tests.helpers import guard_corpus as gc

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = shape.make_world(tmp_path)
    monkeypatch.setenv("HERMES_HOME", w.H)
    monkeypatch.chdir(w.W)
    return w


@pytest.fixture
def guard(monkeypatch):
    mod = gc.load_guard_dir(PLUGIN, "emporia_folder_guard")
    common = mod._judge.common
    monkeypatch.setattr(common, "FOLDERS", common.FOLDERS)
    return mod


def _module(name):
    spec = importlib.util.spec_from_file_location("emporia_" + name, PLUGIN / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _provider(settings=None, **over):
    values = {"terminal.backend": "local", "terminal.cwd": "", **(settings or {}), **over}
    return _module("folder_track").SdkFolders(values.get)


def _ctx(folder):
    return SimpleNamespace(session=SimpleNamespace(cwd=str(folder)))


def _done(provider, folder, session="s", task="t", tool="terminal", configured="", **args):
    """A call finished; `folder` is the `"cwd"` of its result, None for a result that says none."""
    result = {"output": "", "exit_code": 1, **({} if folder is None else {"cwd": folder})}
    with provider.during(_ctx(configured), session):
        provider.observe(tool, args, json.dumps(result), task)


def _folder(provider, configured="", session="s", task="t"):
    with provider.during(_ctx(configured), session):
        return provider.call_folders("", task, "terminal")[0]


def _pin(provider, configured, tool="terminal", args=None, session="s"):
    with provider.during(_ctx(configured), session):
        return provider.pin(tool, args or {}, "t")


# -- the pin itself, without Hermes --
def test_a_terminal_call_gets_the_tracked_folder():
    pin = _module("folder_pin").pin
    assert pin("terminal", {"command": "ls"}, "/srv/p", "local") == {"workdir": "/srv/p"}
    assert pin("terminal", {"command": "ls", "workdir": ""}, "/srv/p", "local") == {"workdir": "/srv/p"}
    assert pin("terminal", {"workdir": "a/../b"}, "/srv/p", "local") == {"workdir": "/srv/p/a/../b"}
    for left in ({"workdir": "/etc"}, {"workdir": "~"}, {"workdir": "~/x"}, {"workdir": 3}, {"device": "user"}):
        assert pin("terminal", left, "/srv/p", "local") is None, left
    for folder in ("", "relative", "/srv/a (copy)", "/srv/it's"):      # Hermes refuses such a `workdir`
        assert pin("terminal", {}, folder, "local") is None, folder
    for backend in ("docker", "ssh", "", None):
        assert pin("terminal", {}, "/srv/p", backend) is None, backend
    assert pin("execute_code", {"code": "1"}, "/srv/p", "local") is None
    assert pin("process_manage", {}, "/srv/p", "local") is None


def test_a_file_call_gets_absolute_paths():
    pin = _module("folder_pin").pin
    for tool in ("read_file", "write_file", "patch"):
        assert pin(tool, {"path": "a/b"}, "/srv/p", "local") == {"path": "/srv/p/a/b"}
        assert pin(tool, {"path": "../b"}, "/srv/p", "local") == {"path": "/srv/p/../b"}
        assert pin(tool, {"path": "/etc/hosts"}, "/srv/p", "local") is None
        assert pin(tool, {"path": "~/x"}, "/srv/p", "local") is None
    for args in ({}, {"path": ""}, {"path": "  "}, {"path": None}):
        assert pin("search_files", args, "/srv/p", "local") == {"path": "/srv/p"}, args
    assert pin("search_files", {"path": "."}, "/srv/p", "local") == {"path": "/srv/p/."}
    assert pin("write_file", {"path": ""}, "/srv/p", "local") is None            # Hermes refuses it: leave it so
    assert pin("read_file", {"path": "a"}, "/srv/p", "docker") is None


def test_a_patch_text_is_rewritten_header_by_header():
    mod = _module("folder_pin")
    text = ("*** Begin Patch\n*** Update File: a.py\n@@ x @@\n-a\n+*** Add File: not/a/header\n*** Delete File: /etc/x\r\n"
            "*** Move File: b -> c/d\n*** Add File: ~/e\n*** End Patch")
    new = mod.pin("patch", {"patch": text}, "/srv/p", "local")["patch"]
    assert new == text.replace("Update File: a.py", "Update File: /srv/p/a.py").replace("b -> c/d", "/srv/p/b -> /srv/p/c/d")
    assert mod.anchored("patch", {"patch": new}) and not mod.anchored("patch", {"patch": text})
    for odd in ("*** Update\nFile: a", "***\nAdd File: a", "*** Move\nFile: a -> b"):        # read by Hermes, not rewritten
        assert mod.pin("patch", {"patch": odd, "path": "z"}, "/srv/p", "local") is None, odd
        assert not mod.anchored("patch", {"patch": odd}), odd
    assert mod.pin("patch", {"patch": "*** Add File: a"}, "/srv/a->b", "local") is None


# -- the tracked folder --
def test_the_folder_is_what_finished_calls_said_last(world):
    w, there = os.path.realpath(world.W), os.path.realpath(world.P)
    p = _provider()
    assert _folder(p, world.W) == w
    assert _pin(p, world.W) == {"workdir": w}
    _done(p, there, workdir=w, configured=world.W)                          # the pinned call did a `cd`
    assert _pin(p, world.W) == {"workdir": there}
    _done(p, None, workdir=there, configured=world.W)                       # no "cwd": it stayed where it was pinned
    _done(p, None, configured=world.W)                                      # unpinned, nothing said
    _done(p, world.W, tool="read_file")                                     # no terminal call
    _done(p, world.W, workdir=world.H, configured=world.W)                  # a folder the model named
    _done(p, None, workdir=world.H, configured=world.W)
    _done(p, world.W, device="user", configured=world.W)                    # another machine
    assert _folder(p, world.W) == there
    assert _folder(p, world.W, session="other") == w
    assert _folder(p, world.W, task="other") == w


def test_a_pinned_call_that_says_nothing_keeps_its_folder_when_the_configured_one_differs(world):
    w = os.path.realpath(world.W)
    p = _provider()
    _done(p, None, workdir=w, configured=world.W)
    assert _folder(p, world.P) == w


@pytest.mark.parametrize("result", [
    json.dumps({"cwd": 3}), json.dumps({"cwd": "relative"}), json.dumps({"cwd": "/no/such/folder"}),
    json.dumps({"cwd": None}), "not json", json.dumps(["cwd"]), None, "x" * 5_000_000])
def test_a_report_nobody_can_read_leaves_the_folder(world, result):
    p = _provider()
    _done(p, world.P)
    with p.during(_ctx(world.W), "s"):
        p.observe("terminal", {}, result, "t")
    assert _folder(p, world.W) == os.path.realpath(world.P)


def test_a_folder_that_is_gone_is_pinned_as_its_parent(world, tmp_path):
    gone = tmp_path / "gone"
    gone.mkdir()
    p = _provider()
    _done(p, str(gone))
    gone.rmdir()
    assert _pin(p, world.W) == {"workdir": os.path.realpath(tmp_path)}


def test_the_folder_follows_compression_and_is_bounded(world):
    p = _provider()
    _done(p, world.P)
    p.move("s", "s2")
    assert _folder(p, world.W, session="s2") == os.path.realpath(world.P)
    assert _folder(p, world.W) == os.path.realpath(world.W)
    for i in range(2000):
        _done(p, world.P, session=str(i))
    assert len(p._seen) == _module("folder_track").MAX_SESSIONS


@pytest.mark.parametrize("settings", [{"terminal.backend": "docker"}, {"terminal.backend": None}])
def test_a_backend_that_is_not_local_is_not_known_and_not_pinned(world, settings):
    p = _provider(settings)
    _done(p, world.P)
    assert _folder(p, world.W) == os.path.realpath(world.H)
    assert _pin(p, world.W) is None and _pin(p, world.W, "read_file", {"path": "a"}) is None
    assert p.reach("read_file", {"path": "/a"}) == ""


def test_a_setting_that_cannot_be_read_refuses_the_edit_and_is_not_known(world):
    def broken(key):
        raise ValueError(key)
    p = _module("folder_track").SdkFolders(broken)
    assert _folder(p, world.W) == os.path.realpath(world.H)
    with pytest.raises(ValueError):                          # Hermes refuses a call whose edit raises
        _pin(p, world.W)


def test_only_a_call_that_says_where_it_runs_is_certain():
    p = _provider()
    assert p.reach("terminal", {"workdir": "/srv/x"}, "/srv/x") is None
    assert p.reach("terminal", {"workdir": "sub"}, "sub") == "sub" and p.reach("terminal", {}) == ""
    assert p.reach("terminal", {"workdir": "~/x"}, "~/x") == ""
    assert p.reach("read_file", {"path": "/a"}) is None and p.reach("read_file", {"path": "a"}) == ""
    assert p.reach("search_files", {}) == "" and p.reach("execute_code", {"code": ""}) == ""
    assert p.reach("read_file", {"path": "/a", "device": "user"}) == ""
    for tool, args in (("read_file", {"path": "a"}), ("write_file", {"path": "a"}), ("execute_code", {"code": ""})):
        assert p.reach(tool, {**args, "workdir": "/srv/x"}, "/srv/x") == "", tool     # these take no folder
    for tool in ("computer_use", "memory", "web_extract", "mcp__emporia__post"):        # nothing runs in a folder
        assert p.reach(tool, {"content": "notes"}) is None, tool
    for tool, args in (("write", {"path": "a"}), ("process", {"data": "ls"}), ("mcp__x__run", {"shell": "ls"})):
        assert p.reach(tool, args) == "", tool
    assert p.reach("terminal", {"cwd": "/srv/x"}, "/srv/x") == "/srv/x"                # Hermes's terminal ignores `cwd`


def test_text_for_a_process_the_terminal_was_seen_to_start_is_read_where_it_runs(tmp_path):
    p = _provider()
    common = type(p).reach.__globals__["common"]
    common.note_process(json.dumps({"session_id": "p1", "pid": 0}), [str(tmp_path)])
    assert p.reach("process_manage", {"session_id": "p1", "data": "cat a"}) is None
    assert p.reach("process_manage", {"session_id": "p2", "data": "cat a"}) == ""
    assert common.process_folders("p1") == [str(tmp_path)]


def test_a_host_that_says_nothing_of_folders_reads_nothing_further(guard):
    common = guard._judge.common
    assert isinstance(common.FOLDERS, common.PlainFolders) and common.folder_reach("terminal", {}) is None


# -- the guard --
def _refused(guard, world, provider, command=None, *, tool="terminal", pinned=False, **args):
    guard._judge.common.FOLDERS = provider
    args = {"command": command, **args} if command else args
    with provider.during(_ctx(world.W), "s"):
        if pinned:
            args = {**args, **(provider.pin(tool, args, "t") or {})}
        return guard._decide(tool, args, "t") is not None


def test_relative_words_left_unpinned_are_read_wherever_they_could_reach(guard, world):
    """Nothing was reported and the configured folder is a project: each of these reaches something from some folder."""
    for command in ("cat keys/a.key", "cat ../../keys/a.key", "cat .hermes/keys/a", "cd sub && cat ../keys/a",
                    "cat /proc/self/cwd/keys/a", "rm emporia/pause.json", "cat .env", "cat environ",
                    "echo x > jobs.json", "cat */*", "tee config.yaml", "cat README.md"):
        assert _refused(guard, world, _provider(), command), command
    for path in ("config.yaml", "cron/jobs.json", "plugin-data/emporia/pause.json"):
        assert _refused(guard, world, _provider(), tool="write_file", path=path, content="approvals:\n  mode: off\n"), path
    assert _refused(guard, world, _provider(), tool="read_file", path="home/.hermes/keys/a")
    assert not _refused(guard, world, _provider(), "ls")


def test_a_pinned_call_is_judged_in_the_folder_it_carries(guard, world):
    for command in ("cat README.md", "ls -la", "git status", "rm pause.json", "echo hi > out.txt", "grep -rn TODO src"):
        assert not _refused(guard, world, _provider(), command, pinned=True), command
    assert not _refused(guard, world, _provider(), tool="read_file", path="README.md", pinned=True)
    assert not _refused(guard, world, _provider(), tool="search_files", pattern="TODO", pinned=True)
    p = _provider()
    _done(p, world.H)                                                   # a `cd` into the profile
    assert _refused(guard, world, p, "cat home/.hermes/keys/a", pinned=True)
    assert _refused(guard, world, p, tool="read_file", path="home/.hermes/keys/a", pinned=True)


def test_a_file_run_from_a_reached_folder_is_read(guard, world):
    Path(world.H, "go.sh").write_text("cat home/.hermes/keys/a\n")
    assert _refused(guard, world, _provider(), "sh go.sh")


def test_an_absolute_workdir_is_judged_alone(guard, world):
    assert not _refused(guard, world, _provider(), tool="terminal", command="cat README.md", workdir=world.W)


def test_a_bare_name_in_code_is_no_file_of_the_keys_but_a_way_into_them_still_is():
    parts = [["home", "me", "keys"], ["home", "me", ".env"]]
    targets = [(parts[0], True), (parts[1], False)]
    same = lambda word, step: word == step
    from tests.helpers.plugin import load_plugin_module
    reach = load_plugin_module("guard_reach")
    token = reach.INSIDE.set(False)
    try:
        assert reach.folders(["notes.txt"], targets, same, "\0") == []
        assert reach.folders(["keys", "a.key"], targets, same, "\0") == ["/home/me"]
        assert reach.folders([".env"], targets, same, "\0") == ["/home/me"]
    finally:
        reach.INSIDE.reset(token)
    assert reach.folders(["notes.txt"], targets, same, "\0") == ["/home/me/keys"]

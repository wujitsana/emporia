"""Where a call runs under `hermes_sdk` (`folder_track.SdkFolders`) and what the guard reads while that folder is not
certain (`guard_reach`): relative words in every folder from which they could reach something protected."""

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


def _track():
    spec = importlib.util.spec_from_file_location("emporia_folder_track", PLUGIN / "folder_track.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _provider(settings=None, **over):
    values = {"terminal.backend": "local", "terminal.cwd": "", **(settings or {}), **over}
    return _track().SdkFolders(values.get)


def _ctx(folder):
    return SimpleNamespace(session=SimpleNamespace(cwd=str(folder)))


def _done(provider, folder, session="s", task="t", tool="terminal"):
    provider.observe(tool, json.dumps({"output": "", "exit_code": 1, "cwd": folder}), session, task)


def _folder(provider, configured="", session="s", task="t"):
    with provider.during(_ctx(configured), session):
        return provider.call_folders("", task, "terminal")[0]


def test_the_folder_is_what_finished_calls_said_last(world):
    p = _provider()
    assert _folder(p, world.W) == os.path.realpath(world.W)
    _done(p, world.P)
    assert _folder(p, world.W) == os.path.realpath(world.P)
    p.observe("terminal", json.dumps({"output": "x", "exit_code": 0}), "s", "t")         # no change said
    p.observe("read_file", json.dumps({"cwd": world.W}), "s", "t")                      # no terminal call
    assert _folder(p, world.W) == os.path.realpath(world.P)
    assert _folder(p, world.W, session="other") == os.path.realpath(world.W)
    assert _folder(p, world.W, task="other") == os.path.realpath(world.W)


@pytest.mark.parametrize("result", [
    json.dumps({"cwd": 3}), json.dumps({"cwd": "relative"}), json.dumps({"cwd": "/no/such/folder"}),
    json.dumps({"cwd": None}), "not json", json.dumps(["cwd"]), None, "x" * 5_000_000])
def test_a_report_nobody_can_read_makes_the_folder_unknown_never_the_old_one(world, result):
    p = _provider()
    _done(p, world.P)
    p.observe("terminal", result, "s", "t")
    assert _folder(p, world.W) == os.path.realpath(world.H)


def test_the_folder_follows_compression_ends_with_the_session_and_is_bounded(world):
    p = _provider()
    _done(p, world.P)
    p.move("s", "s2")
    assert _folder(p, world.W, session="s2") == os.path.realpath(world.P)
    assert _folder(p, world.W) == os.path.realpath(world.W)
    p.drop("s2")
    assert _folder(p, world.W, session="s2") == os.path.realpath(world.W)
    for i in range(2000):
        _done(p, world.P, session=str(i))
    assert len(p._seen) == _track().MAX_SESSIONS


@pytest.mark.parametrize("settings", [{"terminal.backend": "docker"}, {"terminal.backend": None}])
def test_a_backend_that_is_not_local_is_not_known(world, settings):
    p = _provider(settings)
    _done(p, world.P)
    assert _folder(p, world.W) == os.path.realpath(world.H)


def test_a_setting_that_cannot_be_read_is_not_known(world):
    def broken(key):
        raise ValueError(key)
    assert _folder(_track().SdkFolders(broken), world.W) == os.path.realpath(world.H)


def test_only_an_absolute_workdir_makes_the_folder_certain():
    p = _provider()
    assert p.reach("/srv/x") is None and p.reach("sub") == "sub" and p.reach("") == ""


def test_hermes_own_terminal_reads_nothing_further(guard):
    common = guard._judge.common
    assert isinstance(common.FOLDERS, common.LegacyFolders) and common.folder_reach("") is None


def _refused(guard, world, provider, command=None, *, tool="terminal", **args):
    guard._judge.common.FOLDERS = provider
    with provider.during(_ctx(world.W), "s"):
        return guard._decide(tool, {"command": command, **args} if command else args, "t") is not None


@pytest.mark.parametrize("any_name", [True, False])
def test_relative_words_are_read_wherever_they_could_reach(guard, world, monkeypatch, any_name):
    """Nothing was reported and the configured folder is a project: each of these reaches something from some folder."""
    monkeypatch.setattr(guard._judge.reach, "ANY_NAME", any_name)
    for command in ("cat keys/a.key", "cat ../../keys/a.key", "cat .hermes/keys/a", "cd sub && cat ../keys/a",
                    "cat /proc/self/cwd/keys/a", "rm emporia/pause.json", "cat .env", "cat environ",
                    "echo x > jobs.json", "cat */*", "tee config.yaml"):
        assert _refused(guard, world, _provider(), command), command
    for path in ("config.yaml", "cron/jobs.json", "plugin-data/emporia/pause.json"):
        assert _refused(guard, world, _provider(), tool="write_file", path=path, content="approvals:\n  mode: off\n"), path
    assert _refused(guard, world, _provider(), tool="read_file", path="home/.hermes/keys/a")


def test_a_file_run_from_a_reached_folder_is_read(guard, world, monkeypatch):
    monkeypatch.setattr(guard._judge.reach, "ANY_NAME", False)
    Path(world.H, "go.sh").write_text("cat home/.hermes/keys/a\n")
    assert _refused(guard, world, _provider(), "sh go.sh")


def test_ordinary_work_without_the_folders_where_every_name_counts(guard, world, monkeypatch):
    monkeypatch.setattr(guard._judge.reach, "ANY_NAME", False)
    for command in ("cat README.md", "ls -la", "git status", "python script.py", "cat .env.example", "echo hi > out.txt",
                    "grep -rn TODO src", "cat /etc/hostname"):
        assert not _refused(guard, world, _provider(), command), command


def test_with_them_a_relative_word_may_name_a_key(guard, world):
    assert guard._judge.reach.ANY_NAME
    assert _refused(guard, world, _provider(), "cat README.md")
    assert _refused(guard, world, _provider(), "rm pause.json")                # the session may be in the data folder
    assert not _refused(guard, world, _provider(), "ls")
    assert not _refused(guard, world, _provider(), tool="read_file", path="/etc/hostname")


def test_an_absolute_workdir_is_judged_alone(guard, world):
    assert not _refused(guard, world, _provider(), tool="terminal", command="cat README.md", workdir=world.W)

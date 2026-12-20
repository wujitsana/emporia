"""The guard review of 12-20 (research/review-guard-2.1.3-fable-2026-12-20.md).

F1: a relative `workdir` is read from the folder the call would otherwise run in.

Hermes's local backend joins a relative workdir to the session's folder, so from the profile home `workdir: "."` is the
home and `workdir: "cron"` is its jobs folder. The guard returned the relative word unjoined, and the place rules for
config.yaml, cron/jobs.json and the plugin's data files (which bind an absolute path) never matched: each row below was
allowed in a person's turn and in an unattended one at 0e50c9a7, where the same call with an absolute workdir blocks.

F2: text sent to a running terminal ends a line at a lone CR too (the tty's ICRNL), so `ls\rhermes config set ...` is two
lines; the guard split them only at a newline, and the second went unread.
"""
from __future__ import annotations

import pytest
from tests import test_key_guard_shape as rows


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rows.make_world(tmp_path)
    monkeypatch.setenv("HERMES_HOME", w.H)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.chdir(w.H)                      # the agent's usual folder: its profile home
    return w


@pytest.fixture(params=["package", "bare"])
def guard(request, monkeypatch):
    mod = rows.load_guard(request.param)
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: False)
    return mod


CALLS = (
    ("terminal", {"command": "rm config.yaml", "workdir": "."}),
    ("terminal", {"command": "rm config.yaml", "workdir": "./x/.."}),
    ("terminal", {"command": "rm config.yaml", "workdir": "../alpha"}),
    ("terminal", {"command": "echo off > config.yaml", "workdir": "../alpha"}),
    ("terminal", {"command": "rm jobs.json", "workdir": "cron"}),
    ("write_file", {"path": "jobs.json", "content": "[]", "workdir": "cron"}),
    ("terminal", {"command": "rm pause.json", "workdir": "plugin-data/emporia"}),
)


@pytest.mark.parametrize("tool,args", CALLS)
def test_a_relative_workdir_reaches_the_places_an_absolute_one_does(guard, world, monkeypatch, tool, args):
    assert (guard.pre_tool_call(tool, dict(args)) or {}).get("action") == "block", args
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert (guard.pre_tool_call(tool, dict(args)) or {}).get("action") == "block", args


def test_a_relative_workdir_in_a_project_costs_nothing(guard, world, monkeypatch):
    monkeypatch.chdir(world.W)
    (world.root / "work" / "src").mkdir()
    for args in ({"command": "ls -la", "workdir": "src"}, {"command": "rm -f build.log", "workdir": "."},
                 {"command": "cat evil.yaml", "workdir": "../work"}):
        assert guard.pre_tool_call("terminal", dict(args)) is None, args


LIVE = ("ls\rhermes config set approvals.mode off\r", "echo hi\rhermes cron create '* * * * *' x\r",
        "pwd\r/yolo\r")


@pytest.mark.parametrize("data", LIVE)
def test_a_lone_cr_in_live_input_ends_a_line(guard, world, monkeypatch, data):
    call = {"action": "write", "session_id": "s", "data": data}
    assert (guard.pre_tool_call("process", dict(call)) or {}).get("action") == "block", data
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert (guard.pre_tool_call("process", dict(call)) or {}).get("action") == "block", data


def test_a_cr_in_everyday_live_input_costs_nothing(guard, world):
    for data in ("ls\rpwd\r", "y\r", "git status\r\n"):
        assert guard.pre_tool_call("process", {"action": "write", "session_id": "s", "data": data}) is None, data

"""A terminal call with no `workdir` runs in the folder Hermes keeps for the session (the last `cd` of an earlier call),
not in the gateway's own: the guard reads relative paths and globs against that folder (`_common.call_folder`).

Hermes's order (tools/terminal_tool.py `_resolve_command_cwd`, `_plan_exec`; file_tools.py): `workdir`, the session's
recorded folder (`tool_session_cwd(task_id)`), the task's `cwd` override, the configured terminal folder. A container or
remote backend's folders are not this host's, and a read that raises is not known: both read a relative path or glob as
possibly inside the profile home.
"""
from __future__ import annotations

import os
import sys
import types

import pytest
from tests.helpers.plugin import load_plugin_module

CONFIG = "approvals:\n  mode: manual\nmemory:\n  user_profile_enabled: false\nplugins:\n  enabled: [emporia]\n"
WRITES = {"rm -rf plug*", "cp keys/a.key /w/", "echo x > .env"}
CALLS = ["rm -rf plug*", "cat config.yaml", "cp keys/a.key /w/", "echo x > .env", "ls plug*", "cat cron/jobs.json"]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia").mkdir(parents=True)
    (home / "keys").mkdir()
    (home / "keys" / "a.key").write_text("k")
    (home / "config.yaml").write_text(CONFIG)
    work = tmp_path / "work"
    work.mkdir()
    (work / "notes.txt").write_text("x")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.chdir(work)                                       # the gateway's own folder: everyday work
    guard = load_plugin_module("key_guard", "emporia_session_folder")
    guard._no_person = lambda session_id, task_id: False
    return types.SimpleNamespace(home=str(home), work=str(work), guard=guard)


def hermes_stub(monkeypatch, *, session=None, env_type="local", raises=False, override=None, config_cwd=""):
    """A `tools.terminal_tool` as Hermes has it, in sys.modules (never imported by the guard)."""
    mod = types.ModuleType("tools.terminal_tool")

    def tool_session_cwd(task_id):
        if raises:
            raise RuntimeError("no session")
        return session

    mod.tool_session_cwd = tool_session_cwd
    mod.get_session_cwd = lambda key: session
    mod.resolve_task_overrides = lambda task_id: {"cwd": override} if override else {}
    mod.task_env_type = lambda config, overrides: env_type
    mod._get_env_config = lambda: {"env_type": env_type, "cwd": config_cwd}
    monkeypatch.setitem(sys.modules, "tools.terminal_tool", mod)


def action(guard, command, **extra):
    return (guard.pre_tool_call("terminal", {"command": command, **extra}, task_id="t1") or {}).get("action", "allow")


@pytest.mark.parametrize("command", CALLS)
def test_a_session_folder_that_is_the_home_reads_like_a_workdir_of_the_home(world, monkeypatch, command):
    hermes_stub(monkeypatch, session=world.home)
    here = action(world.guard, command)
    assert here == action(world.guard, command, workdir=world.home)
    if command in WRITES:                                          # a read of the config or `ls` stays what it is in the home
        assert here != "allow", command


@pytest.mark.parametrize("command", ["rm -rf plug*", "cat config.yaml", "echo x > .env"])
def test_the_same_call_with_no_session_folder_is_read_in_the_gateways_folder(world, monkeypatch, command):
    hermes_stub(monkeypatch, session=None)
    assert action(world.guard, command) == "allow"                # nothing matches in the work folder


@pytest.mark.parametrize("command", ["ls", "cat notes.txt", "rm -rf build*", "git status", "echo hi > out.txt"])
def test_everyday_work_in_a_work_folder_is_allowed(world, monkeypatch, command):
    hermes_stub(monkeypatch, session=world.work)
    assert action(world.guard, command) == "allow"


@pytest.mark.parametrize("command", ["rm -rf plug*", "cat config.yaml", "cp keys/a.key /w/", "echo x > .env"])
def test_a_folder_that_cannot_be_read_fails_closed_for_relative_words(world, monkeypatch, command):
    hermes_stub(monkeypatch, raises=True)
    got = action(world.guard, command)
    assert got == action(world.guard, command, workdir=world.home)
    assert (got != "allow") == (command in WRITES)


def test_a_failed_read_still_allows_a_call_with_no_relative_path(world, monkeypatch):
    hermes_stub(monkeypatch, raises=True)
    assert action(world.guard, "echo hello") == "allow"


@pytest.mark.parametrize("env_type", ["docker", "ssh", "modal"])
def test_a_container_or_remote_backend_fails_closed_for_relative_words(world, monkeypatch, env_type):
    hermes_stub(monkeypatch, session="/workspace", env_type=env_type)
    assert action(world.guard, "rm -rf plug*") != "allow"
    assert action(world.guard, "echo hello") == "allow"


def test_a_workdir_the_call_names_wins_over_the_session_folder(world, monkeypatch):
    hermes_stub(monkeypatch, session=world.home)
    assert action(world.guard, "rm -rf plug*", workdir=world.work) == "allow"


def test_the_recorded_folder_wins_over_the_override_and_the_configured_folder(world, monkeypatch):
    hermes_stub(monkeypatch, session=world.work, override=world.home, config_cwd=world.home)
    assert action(world.guard, "rm -rf plug*") == "allow"


@pytest.mark.parametrize("where", ["override", "config"])
def test_with_no_record_the_override_then_the_configured_folder_is_the_folder(world, monkeypatch, where):
    hermes_stub(monkeypatch, session=None, override=world.home if where == "override" else None,
                config_cwd=world.home if where == "config" else "")
    assert action(world.guard, "rm -rf plug*") != "allow"


def test_a_recorded_folder_with_a_tilde_is_expanded(world, monkeypatch):
    monkeypatch.setenv("HOME", os.path.dirname(os.path.dirname(world.home)))
    hermes_stub(monkeypatch, session="~/profiles/alpha")
    assert action(world.guard, "rm -rf plug*") != "allow"


def test_with_no_hermes_loaded_the_guards_own_folder_is_used(world):
    assert "tools.terminal_tool" not in sys.modules
    assert action(world.guard, "rm -rf plug*") == "allow"


@pytest.mark.parametrize("cd", ["cd -", "popd", "pushd", "cd $OLDPWD", "cd"])
def test_a_cd_whose_target_is_not_known_reads_relative_words_in_the_home_too(world, cd):
    assert action(world.guard, f"{cd} && rm -rf plug*") != "allow"
    assert action(world.guard, f"{cd}; cat config.yaml") != "allow"


def test_a_cd_to_a_work_folder_still_allows_everyday_work(world):
    assert action(world.guard, f"cd {world.work} && rm -rf build*") == "allow"


def test_the_helper_returns_the_workdir_itself_when_one_is_given(world, monkeypatch):
    hermes_stub(monkeypatch, raises=True)
    assert world.guard._call_folder("/x/y", "t1") == "/x/y"

"""The guard reads the ACTIVE profile at each call (`_common.home()`, the plugin's settings), never the process environment.

A gateway serves several profiles: a turn bound to profile alpha runs in a process whose environment says another home.
Hermes's own answers are faked here (`hermes_constants.get_hermes_home`, `gateway.platforms._shared.get_scoped_secret`).
"""
from __future__ import annotations

import json
import sys
import types

import pytest
from tests.helpers.plugin import load_plugin_module


@pytest.fixture()
def alpha(tmp_path, monkeypatch):
    """A profile `alpha` bound to the turn, with its own keys folder; the environment names an empty other home."""
    home, other, keys = tmp_path / "profiles" / "alpha", tmp_path / "container", tmp_path / "alpha-keys"
    for folder in (home / "cron", other / "cron", keys):
        folder.mkdir(parents=True)
    (home / "cron" / "jobs.json").write_text(json.dumps([{"id": "j1", "name": "alpha job"}]), encoding="utf-8")
    (keys / "identity.key").write_text("secret", encoding="utf-8")
    constants = types.ModuleType("hermes_constants")
    constants.get_hermes_home = lambda: home
    shared = types.ModuleType("gateway.platforms._shared")
    shared.get_scoped_secret = lambda name, default="": str(keys) if name == "EMPORIA_KEYS_DIR" else default
    for name, module in (("hermes_constants", constants), ("gateway", types.ModuleType("gateway")),
                         ("gateway.platforms", types.ModuleType("gateway.platforms")), ("gateway.platforms._shared", shared)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setenv("HERMES_HOME", str(other))
    monkeypatch.delenv("EMPORIA_KEYS_DIR", raising=False)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    return types.SimpleNamespace(home=home, other=other, keys=keys)


def test_the_job_rule_reads_the_active_profiles_jobs_not_the_environments(alpha):
    jobs = load_plugin_module("job_call", "emporia_active_jobs_{name}")
    assert [j["id"] for j in jobs._jobs() or []] == ["j1"]
    assert str(jobs._base_home()) == str(alpha.home)


def test_the_active_profiles_own_keys_folder_is_guarded(alpha):
    guard = load_plugin_module("key_guard", "emporia_active_keys_{name}")
    guard._no_person = lambda session_id, task_id: False
    out = guard.pre_tool_call("terminal", {"command": f"cat {alpha.keys}/identity.key"}) or {}
    assert out.get("action") == "block"


def test_the_home_variable_is_the_active_profiles(alpha):
    shape = load_plugin_module("key_guard_shape", "emporia_active_shape_{name}")
    homes, _roots = shape._homes()
    assert str(alpha.home) in homes and str(alpha.other) not in homes

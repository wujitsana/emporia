"""The guard reads the ACTIVE profile at each call (`_common.home()`, the plugin's settings), never the process environment.

A gateway serves several profiles: a turn bound to profile alpha runs in a process whose environment says another home.
Hermes's own answers are faked here (`hermes_constants.get_hermes_home`, `agent.secret_scope.get_secret`).
"""
from __future__ import annotations

import json
import types

import pytest
from tests.helpers.plugin import load_plugin_module
from tests.helpers.sdk_reads import sdk_reads


@pytest.fixture()
def alpha(tmp_path, monkeypatch):
    """A profile `alpha` bound to the turn, with its own keys folder; the environment names an empty other home."""
    home, other, keys = tmp_path / "profiles" / "alpha", tmp_path / "container", tmp_path / "alpha-keys"
    for folder in (home / "cron", other / "cron", keys):
        folder.mkdir(parents=True)
    (home / "cron" / "jobs.json").write_text(json.dumps([{"id": "j1", "name": "alpha job"}]), encoding="utf-8")
    (keys / "identity.key").write_text("secret", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(other))
    monkeypatch.delenv("EMPORIA_KEYS_DIR", raising=False)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    # what Hermes says of the profile bound to this turn; each test calls it after loading what it asks
    bind = lambda: sdk_reads(monkeypatch, home, {"EMPORIA_KEYS_DIR": str(keys)})
    return types.SimpleNamespace(home=home, other=other, keys=keys, bind=bind)


def test_the_job_rule_reads_the_active_profiles_jobs_not_the_environments(alpha):
    jobs = load_plugin_module("job_call", "emporia_active_jobs_{name}")
    alpha.bind()
    assert [j["id"] for j in jobs._jobs() or []] == ["j1"]
    assert str(jobs._base_home()) == str(alpha.home)


def test_the_active_profiles_own_keys_folder_is_guarded(alpha):
    guard = load_plugin_module("key_guard", "emporia_active_keys_{name}")
    alpha.bind()
    guard._no_person = lambda session_id, task_id: False
    out = guard.pre_tool_call("terminal", {"command": f"cat {alpha.keys}/identity.key"}) or {}
    assert out.get("action") == "block"



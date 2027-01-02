"""A `hermes_sdk` that no longer takes one piece's shape costs that piece only, never the guards; and a load that failed
is said where a person looks."""

from __future__ import annotations

import json
import sys
import time

import pytest

from tests.helpers import fake_sdk
from tests.helpers import guard_corpus as gc
from tests.helpers.sdk_entries import Sdk

from emporia import plugin_wiring

GUARDS = {"before_call", "edit_args", "before_start", "reply_ready", "transform_result", "compacted",
          "subagent_started", "subagent_stopped"}


def _refuses(*_a, **_k):
    raise TypeError("this Hermes has another shape")


@pytest.fixture
def world(tmp_path, monkeypatch):
    fake_sdk.install(monkeypatch)
    here = gc.build_worlds(tmp_path / "w")["plain"]
    monkeypatch.setenv("HERMES_HOME", here.H)
    monkeypatch.chdir(here.shape.W)
    return here


#: (what of the stand-in refuses, what is then missing from the plugin)
PIECES = [
    (("platform", "Platform"), "platforms"),
    (("platform", "PlatformTraits"), "platforms"),
    (("Plugin", "skill"), "skills"),
    (("Plugin", "redaction_patterns"), "redactions"),
    (("Plugin", "session_env"), "session_envs"),
    (("Plugin", "command"), "commands"),
    (("Plugin", "cli_command"), "cli"),
]


@pytest.mark.parametrize("where, gone", PIECES)
def test_a_piece_hermes_does_not_take_costs_that_piece_only(world, tmp_path, monkeypatch, caplog, where, gone):
    sdk = sys.modules["hermes_sdk"]
    monkeypatch.setattr(sdk.platform if where[0] == "platform" else sdk.Plugin, where[1], _refuses)
    entry = Sdk(tmp_path / "package", f"emporia_sdk_without_{where[1].lower()}", monkeypatch, world.H, world.shape.W)
    assert {name for name, _fn in entry.plugin.hooks} == GUARDS
    assert not getattr(entry.plugin, gone)
    for other in {g for _w, g in PIECES} - {gone}:
        assert getattr(entry.plugin, other), other
    assert "Emporia loads without" in caplog.text


def test_a_guard_hermes_does_not_take_ends_the_load(world, tmp_path, monkeypatch):
    del sys.modules["hermes_sdk"].hooks.tool.edit_args
    with pytest.raises(AttributeError):
        Sdk(tmp_path / "package", "emporia_sdk_no_guard", monkeypatch, world.H, world.shape.W)


def test_status_says_when_a_tool_was_refused_for_a_plugin_that_did_not_load(tmp_path, monkeypatch):
    from tests.helpers.plugin import load_plugin_module
    setup_cli = load_plugin_module("setup_cli", "hermes_plugin.emporia.{name}")
    monkeypatch.setattr(setup_cli, "hermes_home", lambda: str(tmp_path))
    log = tmp_path / "plugin-data" / "emporia" / "autonomous-actions.jsonl"
    log.parent.mkdir(parents=True)
    assert setup_cli._guard_gap() == ""
    log.write_text(json.dumps({"at": time.time() - 8 * 86400, "why": plugin_wiring.NOT_LOADED}) + "\nnot json\n[1]\n")
    assert setup_cli._guard_gap() == ""
    with log.open("a") as f:
        f.write(json.dumps({"at": time.time(), "why": plugin_wiring.NOT_LOADED}) + "\n")
    assert "the key guard was off" in setup_cli._guard_gap()


def test_the_plugin_and_the_runtime_name_the_refusal_alike():
    assert plugin_wiring.mark().NOT_LOADED == plugin_wiring.NOT_LOADED

"""A `--` that Hermes's or Emporia's parser takes out hides no command word from the key guard."""

from __future__ import annotations

import pytest

from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard")


def _verdict(command: str, monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda *_a, **_kw: False)
    out = guard.pre_tool_call("terminal", {"command": command}, session_id="s", task_id="t")
    return out and out["action"]


@pytest.mark.parametrize("written,plain", [
    ("hermes emporia -- wallet mainnet on", "hermes emporia wallet mainnet on"),
    ("hermes -- emporia wallet mainnet on", "hermes emporia wallet mainnet on"),
    ("hermes emporia visits -- shop --policy linked", "hermes emporia visits shop --policy linked"),
    ("hermes emporia agent access shop -- --m x", "hermes emporia agent access shop --m x"),
    ("hermes emporia agent -- settings shop --set wake=open", "hermes emporia agent settings shop --set wake=open"),
    ("hermes emporia -- setup --here", "hermes emporia setup --here"),
    ("emporia -- wallet mainnet on", "emporia wallet mainnet on"),
    ("python -m emporia.cli -- wallet mainnet on", "emporia wallet mainnet on"),
    ("emporia visits -- shop --policy linked", "emporia visits shop --policy linked"),
])
def test_the_verdict_is_the_one_without_it(written, plain, monkeypatch):
    assert _verdict(plain, monkeypatch) is not None
    assert _verdict(written, monkeypatch) == _verdict(plain, monkeypatch)

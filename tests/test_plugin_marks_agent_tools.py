"""The plugin asks Hermes to mark agent tools' environment (0.23.6+), and loads without it or when it is refused."""
import importlib.util
import logging
import sys
import types
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
SIBLINGS = ("desktop_guard", "key_guard", "model_declare", "money_guard", "platform_entry", "relay_turn", "session_facts",
            "slash_command", "turn_cap")


@pytest.fixture
def plugin(monkeypatch):
    name = "emporia_plugin_marks"
    spec = importlib.util.spec_from_file_location(name, PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)])
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, mod)
    spec.loader.exec_module(mod)
    for sib in SIBLINGS:                      # the Hermes-bound modules are not under test: stand-ins that do nothing
        stub = types.ModuleType(f"{name}.{sib}")
        stub.__getattr__ = lambda _n: (lambda *a, **k: None)
        monkeypatch.setitem(sys.modules, f"{name}.{sib}", stub)
        monkeypatch.setattr(mod, sib, stub, raising=False)
    return mod


class _Ctx:
    def __init__(self, session_env=None):
        if session_env is not None:
            self.register_session_env = session_env

    def __getattr__(self, name):
        if name == "register_session_env":      # only a Hermes that has it offers it
            raise AttributeError(name)
        return lambda *a, **k: None


def test_register_marks_agent_tools_where_hermes_offers_it(plugin):
    calls = []
    plugin.register(_Ctx(lambda names, resolver: calls.append((list(names), resolver("sid")))))
    assert calls == [(["EMPORIA_AGENT_TOOL"], {"EMPORIA_AGENT_TOOL": "1"})]


def test_register_loads_on_a_hermes_without_it(plugin):
    ctx = _Ctx()
    assert getattr(ctx, "register_session_env", None) is None
    plugin.register(ctx)                      # 0.23.0-0.23.5: no such method, nothing raised


def test_a_refused_mark_is_logged_and_the_plugin_still_loads(plugin, caplog):
    def refuse(names, resolver):
        raise ValueError("session env 'EMPORIA_AGENT_TOOL' is already registered by 'other'")
    with caplog.at_level(logging.DEBUG):
        plugin.register(_Ctx(refuse))
    assert "already registered" in caplog.text

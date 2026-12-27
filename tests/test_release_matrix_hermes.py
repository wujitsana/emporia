"""Two rows of the release matrix (with `tests/test_n1_matrix.py`'s three) that Hermes 1.0.4's auto-update makes the normal state
(audit `research/audit-hermes-1.0.4-fable.md` section 4/5).

* Row 4, plugin new / runtime 2.1.2 or 2.1.1: from Hermes 1.0.4 the plugin moves by itself (`plugins.auto_apply` is on) and the
  runtime stays behind until a person runs `hermes emporia update`. The hooks decide as before, a mainnet payment is refused
  until the runtime is at the pin, the notice says what to run, and the runtime's own line (`whats_next`) says the plugin is ahead.
* Row 5, Hermes 1.0.0 and 1.0.4: the plugin registers on a context with only the 1.0.0 calls and on one with the 1.0.4 additions
  (`active_clients`, `request_client`), the same hooks either way: nothing here reads an attribute 1.0.0 lacks without `getattr`.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest
from tests import test_money_guard as tm

mg = tm.mg
PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
#: The head a runtime of an older release sits at (the plugin pins "a" * 40).
RUNTIMES = {"2.1.2": "b" * 40, "2.1.1": "c" * 40}


@pytest.mark.parametrize("release", sorted(RUNTIMES))
def test_row4_a_new_plugin_over_an_older_runtime_refuses_mainnet_payments_and_says_what_to_run(monkeypatch, tmp_path, release):
    tm._runtime(tmp_path, monkeypatch, head=RUNTIMES[release], pinned="a" * 40)
    assert mg.runtime_is_stale()
    monkeypatch.setattr(mg, "_setting", tm._setting("1"))
    for turn in (tm._person_turn(), tm._relay_turn()):
        out = mg.pre_tool_call(tool_name="mcp__emporia__join_room", args={}, **turn)
        assert out["action"] == "block" and "hermes emporia update" in out["message"]
    assert mg.pre_tool_call(tool_name="mcp__emporia__send_dm", args={}, **tm._person_turn()) is None     # no money: unaffected
    monkeypatch.setattr(mg, "_setting", tm._setting(""))
    assert mg.pre_tool_call(tool_name="mcp__emporia__join_room", args={}, **tm._person_turn()) is None   # testnet: nothing refused
    assert mg.stale_runtime_notice().startswith(mg.STALE_RUNTIME_NOTICE)
    tm._runtime(tmp_path, monkeypatch, head="a" * 40, pinned="a" * 40)                                     # the person ran the update
    assert not mg.runtime_is_stale() and mg.stale_runtime_notice() == ""


def test_row4_the_runtimes_own_line_says_the_plugin_is_ahead_not_that_a_person_must_move_it():
    from emporia import plugin_notice
    assert "ahead" in plugin_notice.NOTICE_START and "newer plugin is available" not in plugin_notice.NOTICE_START


class _Ctx10:
    """What a Hermes 1.0.0 plugin context offers: the hook call and nothing newer."""
    def __init__(self):
        self.hooks = []

    def register_hook(self, name, fn):
        self.hooks.append(name)

    def __getattr__(self, name):
        if name in ("active_clients", "request_client", "register_session_env", "register_redaction_patterns"):
            raise AttributeError(name)
        return lambda *a, **k: None


class _Ctx104(_Ctx10):
    """1.0.4 adds client calls; the plugin may use them only through getattr."""
    def __getattr__(self, name):
        if name in ("active_clients", "request_client"):
            return lambda *a, **k: None
        return super().__getattr__(name)


SIBLINGS = ("desktop_guard", "key_guard", "model_declare", "money_guard", "platform_entry", "relay_turn", "session_facts",
            "setup_cli", "slash_command", "turn_cap")


def _plugin(monkeypatch, name):
    """The plugin's `register` with the Hermes-bound modules stubbed (as `test_plugin_marks_agent_tools` does): the call order is what is read."""
    spec = importlib.util.spec_from_file_location(name, PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)])
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, mod)
    spec.loader.exec_module(mod)
    for sib in SIBLINGS:
        stub = types.ModuleType(f"{name}.{sib}")
        stub.__getattr__ = lambda _n: (lambda *a, **k: None)
        monkeypatch.setitem(sys.modules, f"{name}.{sib}", stub)
        monkeypatch.setattr(mod, sib, stub, raising=False)
    return mod


def test_row5_the_plugin_registers_the_same_hooks_on_hermes_1_0_0_and_1_0_4(monkeypatch):
    old, new = _Ctx10(), _Ctx104()
    _plugin(monkeypatch, "emporia_matrix_plugin_a").register(old)
    _plugin(monkeypatch, "emporia_matrix_plugin_b").register(new)
    assert old.hooks and old.hooks == new.hooks


def test_row5_no_client_call_of_hermes_1_0_4_is_used_without_a_getattr():
    import re
    for path in PLUGIN.glob("*.py"):
        for m in re.finditer(r"\bctx\.(active_clients|request_client)\b", path.read_text(encoding="utf-8")):
            raise AssertionError(f"{path.name}: ctx.{m.group(1)} read as an attribute (Hermes 1.0.0 has none): use getattr(ctx, ..., None)")

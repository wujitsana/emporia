"""A row of the release matrix (beside `tests/test_n1_matrix.py`'s) that Hermes 1.0.4's auto-update makes the normal state
(audit `research/audit-hermes-1.0.4-fable.md` section 4/5).

* Row 4, plugin new / runtime 2.1.2 or 2.1.1: from Hermes 1.0.4 the plugin moves by itself (`plugins.auto_apply` is on) and the
  runtime stays behind until a person runs `hermes emporia update`. The hooks decide as before, a mainnet payment is refused
  until the runtime is at the pin, the notice says what to run, and the runtime's own line (`whats_next`) says the plugin is ahead.
"""
from __future__ import annotations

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

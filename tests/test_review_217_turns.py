"""int-217 re-review S-7: the turn record. (a) a label ends with its turn; (b) a newer person turn in the same session does
not relabel an older running turn; (c) with `display.busy_input_mode: steer` a shared platform's turn is never known as
the person's (no hook sees who sent a steered message). The w9 rules stay: the session decides, an unseen task id does
not sink a person's session, a task known as another kind does."""
from __future__ import annotations

import importlib
from collections import OrderedDict

import pytest

CMD = "emporia wallet limits alpha --max-daily-cents 999999"     # an approve-level command


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    pkg = importlib.import_module("hermes_plugin.emporia.key_guard")
    turns = importlib.import_module("hermes_plugin.emporia.relay_turn")
    monkeypatch.setattr(pkg, "_no_person", getattr(pkg, "_no_person_shipped", pkg._no_person))      # `_no_person_shipped`
    monkeypatch.setattr(turns, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    monkeypatch.setattr(turns, "_setting", lambda name: "")
    for name in ("_origin", "_kind", "_children"):
        monkeypatch.setattr(turns, name, OrderedDict())
    monkeypatch.setattr(turns, "_owner", {})
    monkeypatch.setattr(turns, "_note_turn", lambda *a, **k: None)
    monkeypatch.setattr(turns, "journal", lambda event: None)
    monkeypatch.setattr(turns, "_cron_call", None)
    turns.profile_config.__globals__["_CONFIG_CACHE"].clear()
    return pkg, turns, tmp_path


def verdict(pkg, **ids):
    out = pkg.pre_tool_call("terminal", {"command": CMD}, **ids)
    if out["action"] == "block":
        assert out["message"].startswith(pkg.NOT_ASKED)
        return "not asked"
    return out["action"]


def person(turns, session="S", task="T1", platform="cli"):
    turns.pre_llm_call(platform=platform, session_id=session, task_id=task, user_message="hello", sender_id="uid:1000")


def guest(turns, session="S", task="G1"):
    turns.pre_llm_call(platform="telegram", session_id=session, task_id=task, user_message="hi", sender_id="stranger")


def config(tmp_path, text):
    (tmp_path / "config.yaml").write_text(text)


# -- (a) a label ends with its turn -----------------------------------------------------------------------------------
def test_a_persons_label_ends_with_the_turn(plugin):
    pkg, turns, _ = plugin
    person(turns)
    assert verdict(pkg, session_id="S", task_id="T1") == "approve"
    turns.post_llm_call(session_id="S", task_id="T1")
    assert not turns.person_turn("S", "T1") and not turns.person_turn("S", "")
    assert verdict(pkg, session_id="S", task_id="T1") == "not asked"      # a fork or late call: unknown, blocks
    assert "S" not in turns._kind and "T1" not in turns._kind


def test_the_next_turn_labels_the_session_again(plugin):
    pkg, turns, _ = plugin
    person(turns)
    turns.post_llm_call(session_id="S", task_id="T1")
    person(turns, task="T2")
    assert verdict(pkg, session_id="S", task_id="T2") == "approve"


def test_a_label_that_restricts_outlives_the_turn(plugin):
    """Only the person's label goes: a late call in a relay's or guest's session is still held to it."""
    _, turns, _ = plugin
    turns._remember("R", "emporia", "relay")
    guest(turns, session="Q", task="Q1")
    turns.post_llm_call(session_id="R", task_id="")
    turns.post_llm_call(session_id="Q", task_id="Q1")
    assert turns.autonomous_kind("R", "") == "relay"
    assert turns.autonomous_kind("Q", "Q1", guest=True) == "guest"
    assert not turns.person_turn("Q", "Q1")


def test_the_hook_is_registered_and_declared():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    assert "post_llm_call" in (root / "plugin.yaml").read_text()
    assert 'ctx.register_hook("post_llm_call", relay_turn.post_llm_call)' in (root / "__init__.py").read_text()


# -- (b) a newer person turn does not relabel an older running turn --------------------------------------------------
def test_a_person_turn_beginning_beside_a_running_guest_turn_leaves_it_a_guests(plugin):
    pkg, turns, _ = plugin
    guest(turns)                                            # S, task G1: a guest's turn, running
    person(turns, task="T2")                                # the person's turn begins in S
    assert turns._kind["G1"] == "guest"
    assert turns.autonomous_kind("S", "G1", guest=True) == "guest"
    assert not turns.person_turn("S", "G1")
    assert verdict(pkg, session_id="S", task_id="G1") == "not asked"
    assert turns.person_turn("S", "T2")
    assert verdict(pkg, session_id="S", task_id="T2") == "approve"


def test_a_person_turn_beginning_beside_a_running_relay_turn_leaves_it_the_relays(plugin):
    _, turns, _ = plugin
    turns._remember("S", "emporia", "relay")
    turns._remember("R1", "emporia", "relay", owner="S")
    person(turns, task="T2")
    assert turns.autonomous_kind("S", "R1") == "relay"            # the earlier turn is still the relay's
    assert not turns.person_turn("S", "R1")


def test_the_older_turn_ending_does_not_end_the_newer(plugin):
    _, turns, _ = plugin
    guest(turns)
    person(turns, task="T2")
    turns.post_llm_call(session_id="S", task_id="G1")
    assert turns.person_turn("S", "T2")
    turns.post_llm_call(session_id="S", task_id="T2")
    assert not turns.person_turn("S", "T2")


def test_the_w9_rules_stay(plugin):
    _, turns, _ = plugin
    person(turns, session="p", task="t1")
    person(turns, session="p", task="t2")
    assert "t1" not in turns._kind and "t2" in turns._kind          # R1: a person's earlier task id goes
    assert turns.person_turn("p", "never-seen")                       # an unseen task id does not sink the session
    assert not turns.person_turn("never-seen", "t2")                  # an unseen session does
    assert not turns.person_turn("", "")
    turns._remember("g", "telegram", "guest")
    assert not turns.person_turn("p", "g")                            # a task known as another kind sinks it


# -- (c) steer ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,platform,expected", [
    ("display:\n  busy_input_mode: steer\n", "telegram", False),
    ("display:\n  busy_input_mode: steer\n", "cli", True),
    ("display:\n  busy_input_mode: queue\n", "telegram", True),
    # int-218 S-10: only an explicit `queue` keeps a second sender out; Hermes's default (interrupt) is not queue-only
    ("display:\n  busy_input_mode: interrupt\n", "telegram", False),
    ("display:\n  platforms:\n    telegram:\n      busy_input_mode: steer\n", "telegram", False),
    ("approvals:\n  mode: manual\n", "telegram", False),     # no busy mode named: Hermes's default (interrupt), not queue
    (": : [\n", "telegram", False),        # unreadable: not shown to be queue-only
])
def test_steer_on_a_shared_platform_is_never_the_persons(plugin, tmp_path, text, platform, expected):
    pkg, turns, _ = plugin
    config(tmp_path, text)
    turns._remember("S", platform, "person")
    turns._remember("T1", platform, "person", owner="S")
    assert turns.person_turn("S", "T1") is expected
    assert verdict(pkg, session_id="S", task_id="T1") == ("approve" if expected else "not asked")


def test_steer_by_the_gateways_env_setting(plugin, monkeypatch):
    _, turns, _ = plugin
    monkeypatch.setattr(turns, "_setting", lambda name: "steer" if name == "HERMES_GATEWAY_BUSY_INPUT_MODE" else "")
    turns._remember("S", "telegram", "person")
    turns._remember("T1", "telegram", "person", owner="S")
    assert not turns.person_turn("S", "T1")
    person(turns, session="L", task="L1", platform="cli")
    assert turns.person_turn("L", "L1")


def test_the_gateway_switch_is_a_guarded_env_name():
    from tests.helpers.plugin import load_plugin_module
    assert "HERMES_GATEWAY_BUSY_INPUT_MODE" in load_plugin_module("key_guard_names").HERMES_SWITCHES

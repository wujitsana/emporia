"""A delegated child takes its parent turn's standing in the key guard (relay_turn.inherit), never more."""
import importlib
from collections import OrderedDict

import pytest

CMD = "emporia wallet limits alpha --max-daily-cents 999999"     # an approve-level command


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    pkg = importlib.import_module("hermes_plugin.emporia.key_guard")
    turns = importlib.import_module("hermes_plugin.emporia.relay_turn")
    top = importlib.import_module("hermes_plugin.emporia")
    monkeypatch.setattr(pkg, "_no_person", getattr(pkg, "_no_person_shipped", pkg._no_person))
    monkeypatch.setattr(turns, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    monkeypatch.setattr(turns, "_setting", lambda name: "")
    monkeypatch.setattr(turns, "_origin", OrderedDict())
    monkeypatch.setattr(turns, "_kind", OrderedDict())
    monkeypatch.setattr(turns, "_cron_call", None)
    return pkg, turns, top


def verdict(pkg, **ids):
    out = pkg.pre_tool_call("terminal", {"command": CMD}, **ids)
    if out["action"] == "block":
        assert out["message"].startswith(pkg.NOT_ASKED)
        return "not asked"
    return out["action"]


def start(top, parent="p", child="c"):
    top._subagent_start(parent_session_id=parent, child_session_id=child, parent_turn_id="", child_role="leaf",
                        child_goal="g")


def person_parent(turns):
    turns.pre_llm_call(platform="cli", session_id="p", task_id="", user_message="hello", sender_id="uid:1000")


def test_child_of_a_persons_turn_is_asked(plugin):
    pkg, turns, top = plugin
    person_parent(turns)
    assert verdict(pkg, session_id="c") == "not asked"
    start(top)
    assert verdict(pkg, session_id="c") == "approve"


def test_child_of_a_relay_turn_is_refused(plugin):
    pkg, turns, top = plugin
    turns._remember("p", "emporia", "relay")
    start(top)
    assert turns._kind["c"] == "relay"
    assert verdict(pkg, session_id="c") == "not asked"


def test_child_of_an_unknown_parent_stays_unknown(plugin):
    pkg, turns, top = plugin
    start(top, parent="nobody")
    assert "c" not in turns._kind
    assert verdict(pkg, session_id="c") == "not asked"


def test_child_noted_later_as_something_else_is_refused(plugin):
    pkg, turns, top = plugin
    person_parent(turns)
    start(top)
    turns._remember("t1", "emporia", "relay")           # its task id is known as another kind
    assert verdict(pkg, session_id="c", task_id="t1") == "not asked"


def test_parent_evicted_before_the_child_starts(plugin):
    pkg, turns, top = plugin
    person_parent(turns)
    turns._kind.clear()
    start(top)
    assert verdict(pkg, session_id="c") == "not asked"


def test_table_stays_bounded(plugin, monkeypatch):
    _, turns, _ = plugin
    monkeypatch.setattr(turns, "_MAX", 3)
    turns._remember("p", "cli", "person")
    for i in range(10):
        turns.inherit("p", f"c{i}")
    assert len(turns._kind) <= 3


def test_subagent_stop_clears_the_child(plugin):
    pkg, turns, top = plugin
    person_parent(turns)
    start(top)
    top._subagent_stop(parent_session_id="p", child_session_id="c", child_status="completed")
    assert "c" not in turns._kind
    assert verdict(pkg, session_id="c") == "not asked"


def test_composed_handler_still_records_the_desktop_pair(plugin):
    _, _, top = plugin
    desktop = importlib.import_module("hermes_plugin.emporia.desktop_guard")
    start(top, parent="pp", child="cc")
    assert desktop._parent.get("cc") == "pp"


def test_a_failing_inherit_does_not_skip_the_desktop_pair(plugin, monkeypatch):
    _, turns, top = plugin
    desktop = importlib.import_module("hermes_plugin.emporia.desktop_guard")

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(turns, "inherit", boom)
    start(top, parent="p2", child="c2")
    assert desktop._parent.get("c2") == "p2"


# -- the child's own turn is never more than its parent's -------------------------------------------------------------
def child_turn(turns, **kw):
    turns.pre_llm_call(platform=kw.pop("platform", ""), session_id="c", task_id="ct", parent_session_id="p",
                       user_message="go", **kw)


@pytest.mark.parametrize("parent_kind", ["guest", "cron", "relay", "rounds"])
def test_child_turn_under_a_non_person_parent_blocks(plugin, parent_kind):
    pkg, turns, _ = plugin
    turns._remember("p", "telegram", parent_kind)
    child_turn(turns)
    assert turns._kind.get("c") != "person" and turns._kind.get("ct") != "person"
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


def test_child_turn_under_an_unknown_parent_blocks(plugin):
    pkg, turns, _ = plugin
    child_turn(turns)
    assert "person" not in turns._kind.values()
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


def test_child_turn_under_a_person_parent_still_asks(plugin):
    pkg, turns, _ = plugin
    person_parent(turns)
    child_turn(turns, platform="cli")
    assert verdict(pkg, session_id="c", task_id="ct") == "approve"


@pytest.mark.parametrize("parent_kind", ["guest", "cron", "relay"])
def test_a_call_with_only_the_parent_id_never_raises_the_parent(plugin, parent_kind):
    pkg, turns, _ = plugin
    turns._remember("p", "telegram", parent_kind)
    turns.pre_llm_call(platform="cli", parent_session_id="p", user_message="go")
    assert turns._kind["p"] != "person"
    assert verdict(pkg, session_id="p") == "not asked"


def test_inherit_does_not_raise_a_known_child(plugin):
    _, turns, _ = plugin
    person_parent(turns)
    turns._remember("c", "telegram", "guest")
    turns.inherit("p", "c")
    assert turns._kind["c"] == "guest"

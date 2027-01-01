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
    top = importlib.import_module("hermes_plugin.emporia.hook_bodies")
    monkeypatch.setattr(pkg, "_no_person", getattr(pkg, "_no_person_shipped", pkg._no_person))
    monkeypatch.setattr(turns, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    monkeypatch.setattr(turns, "_setting", lambda name: "")
    monkeypatch.setattr(turns, "_origin", OrderedDict())
    monkeypatch.setattr(turns, "_kind", OrderedDict())
    monkeypatch.setattr(turns, "_children", OrderedDict())
    monkeypatch.setattr(turns, "_owner", {})
    monkeypatch.setattr(turns, "_note_turn", lambda *a, **k: None)
    monkeypatch.setattr(turns, "journal", lambda event: None)
    monkeypatch.setattr(turns, "_cron_call", None)
    return pkg, turns, top


def verdict(pkg, **ids):
    out = pkg.pre_tool_call("terminal", {"command": CMD}, **ids)
    if out["action"] == "block":
        assert out["message"].startswith(pkg.NOT_ASKED)
        return "not asked"
    return out["action"]


def start(top, parent="p", child="c"):
    top.subagent_start(parent_session_id=parent, child_session_id=child, parent_turn_id="", child_role="leaf",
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
    top.subagent_stop(parent_session_id="p", child_session_id="c", child_status="completed")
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
    turns.pre_llm_call(platform=kw.pop("platform", "subagent"), session_id="c", task_id="ct", parent_session_id="p",
                       user_message="go", sender_id="", **kw)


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
    child_turn(turns)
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


# -- the real Hermes shape (agent/subagents/spawn.py, agent/turn_context.py): platform "subagent", an empty sender id,
#    the parent's id given; subagent_start before or after the child's own pre_llm_call. Review S3 and S4. ------------
def relay_parent(turns):
    turns.pre_llm_call(platform="emporia", session_id="p", task_id="pt", user_message="x", sender_id="agent:x")


@pytest.mark.parametrize("start_first", [True, False])
def test_s3_row1_a_persons_child_is_the_persons(plugin, start_first):
    pkg, turns, top = plugin
    person_parent(turns)
    if start_first:
        start(top)
    child_turn(turns)
    if not start_first:
        start(top)
    assert turns._kind["c"] == "person" and turns.person_turn("c", "ct")
    assert verdict(pkg, session_id="c", task_id="ct") == "approve"


@pytest.mark.parametrize("start_first", [True, False])
def test_s3_row2_a_relay_childs_limits_apply(plugin, start_first):
    pkg, turns, top = plugin
    relay_parent(turns)
    if start_first:
        start(top)
    child_turn(turns)
    if not start_first:
        start(top)
    assert turns._kind["c"] == "relay" and turns._kind["ct"] == "relay"
    assert turns.autonomous_kind("c", "ct") == "relay"
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


@pytest.mark.parametrize("parent_kind,label", [("rounds", "rounds"), ("cron", "cron"), ("guest", "guest")])
def test_a_child_takes_exactly_its_parents_label(plugin, parent_kind, label):
    _, turns, top = plugin
    turns._remember("p", "telegram", parent_kind)
    start(top)
    child_turn(turns)
    assert turns._kind["c"] == label and turns._kind["ct"] == label


def test_s4_row1_forget_removes_the_childs_task_ids(plugin):
    pkg, turns, top = plugin
    person_parent(turns)
    start(top)
    child_turn(turns)
    top.subagent_stop(parent_session_id="p", child_session_id="c", child_status="completed")
    assert "c" not in turns._kind and "ct" not in turns._kind
    assert not turns.person_turn("c", "ct")
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


def test_s4_row2_an_evicted_parent_removes_the_childs_entries(plugin):
    pkg, turns, top = plugin
    person_parent(turns)
    start(top)
    child_turn(turns)
    del turns._kind["p"]
    child_turn(turns)
    assert "c" not in turns._kind and "ct" not in turns._kind
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


def test_s4_row3_an_unknown_session_with_a_known_person_task_is_not_the_persons(plugin):
    _, turns, _ = plugin
    turns._remember("t", "cli", "person")
    assert turns.person_turn("", "t")
    assert not turns.person_turn("zz", "t")
    # the session decides: a person's session with a task id never noted is the person's (Hermes hands some tool
    # calls the tool reference's own task id); a task id noted as anything else sinks it
    assert turns.person_turn("t", "zz")
    turns._remember("g", "telegram", "guest")
    assert not turns.person_turn("t", "g")
    assert not turns.person_turn()


def test_s4_row4_a_child_named_under_another_parent_is_never_more_than_either(plugin):
    pkg, turns, top = plugin
    person_parent(turns)                                              # p: the person's
    turns.pre_llm_call(platform="telegram", session_id="p2", task_id="", user_message="x", sender_id="stranger")
    start(top, parent="p2")                                           # the child was started by p2 (a guest)
    child_turn(turns)                                                 # ... but its own turn names p
    assert turns._kind["c"] == "guest" and turns._kind["ct"] == "guest"
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


def test_s4_row5_a_registered_child_without_a_parent_id_stays_its_parents(plugin):
    pkg, turns, top = plugin
    relay_parent(turns)
    start(top)
    turns.pre_llm_call(platform="cli", session_id="c", task_id="ct", user_message="go", sender_id="uid:1000")
    assert turns._kind["c"] == "relay"
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


@pytest.mark.parametrize("parent_kind", ["guest", "relay", "cron"])
def test_s4_row6_a_parent_only_call_leaves_the_parent_alone(plugin, parent_kind):
    _, turns, _ = plugin
    person_parent(turns)
    turns.pre_llm_call(platform="telegram", session_id="", task_id="x", parent_session_id="p", user_message="go",
                       sender_id="stranger")
    assert turns._kind["p"] == "person" and turns.person_turn("p", "")


def test_a_subagent_with_no_known_parent_is_unknown(plugin):
    pkg, turns, _ = plugin
    turns.pre_llm_call(platform="subagent", session_id="c", task_id="ct", user_message="go", sender_id="")
    assert "c" not in turns._kind and "ct" not in turns._kind
    assert verdict(pkg, session_id="c", task_id="ct") == "not asked"


def test_a_grandchild_takes_the_chain(plugin):
    pkg, turns, top = plugin
    relay_parent(turns)
    start(top)
    child_turn(turns)
    top.subagent_start(parent_session_id="c", child_session_id="g", parent_turn_id="", child_role="leaf", child_goal="g")
    turns.pre_llm_call(platform="subagent", session_id="g", task_id="gt", parent_session_id="c", user_message="go",
                       sender_id="")
    assert turns._kind["g"] == "relay" and turns._kind["gt"] == "relay"
    assert verdict(pkg, session_id="g", task_id="gt") == "not asked"


def test_a_persons_grandchild_is_the_persons(plugin):
    pkg, turns, top = plugin
    person_parent(turns)
    start(top)
    child_turn(turns)
    top.subagent_start(parent_session_id="c", child_session_id="g", parent_turn_id="", child_role="leaf", child_goal="g")
    turns.pre_llm_call(platform="subagent", session_id="g", task_id="gt", parent_session_id="c", user_message="go",
                       sender_id="")
    assert verdict(pkg, session_id="g", task_id="gt") == "approve"


def test_eviction_takes_a_session_and_its_task_ids_together(plugin, monkeypatch):
    _, turns, top = plugin
    monkeypatch.setattr(turns, "_MAX", 6)
    person_parent(turns)
    for i in range(20):
        turns.inherit("p", f"c{i}")
        turns.pre_llm_call(platform="subagent", session_id=f"c{i}", task_id=f"t{i}", parent_session_id="p",
                           user_message="go", sender_id="")
        assert len(turns._kind) <= 6
    for task, owner in turns._owner.items():
        assert owner in turns._kind and task in turns._kind          # no task outlives its session
    assert all(k in turns._kind for k in turns._owner)


def test_a_top_level_turn_drops_its_earlier_task_ids(plugin):
    _, turns, _ = plugin
    turns.pre_llm_call(platform="cli", session_id="p", task_id="t1", user_message="a")
    turns.pre_llm_call(platform="cli", session_id="p", task_id="t2", user_message="b")
    assert "t1" not in turns._kind and "t2" in turns._kind


def test_a_label_moves_down_never_up_within_a_turn(plugin):
    _, turns, _ = plugin
    person_parent(turns)
    turns._remember("p", "cli", "guest")            # down: allowed (session_facts' guest write)
    assert turns._kind["p"] == "guest"
    turns._remember("p", "cli", "person")           # up: refused
    assert turns._kind["p"] == "guest"
    assert turns.demote("p", "p", "pt", "cli") is False


def test_session_facts_guest_write_moves_a_persons_turn_down(plugin):
    _, turns, _ = plugin
    person_parent(turns)
    turns._remember("pt", "cli", "person", owner="p")
    assert turns.demote("p", "p", "pt", "cli")
    assert turns._kind["p"] == "guest" and turns._kind["pt"] == "guest"


def test_a_restamp_never_makes_a_person_entry_and_keeps_read_foreign(plugin, tmp_path):
    import json
    _, turns, _ = plugin
    turns._stamped.clear()
    turns._ended.clear()
    turns._restamp("s-person", "person")
    assert not (tmp_path / "plugin-data" / "emporia" / turns.STATE_FILE).exists()
    turns._restamp("s-relay", "relay")
    entry = json.loads((tmp_path / "plugin-data" / "emporia" / turns.STATE_FILE).read_text())["turns"]["s-relay"]
    assert entry["origin"] == "relay" and entry["read_foreign"] is True

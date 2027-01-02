"""Hermes may refuse a call before this plugin's `pre_tool_call` is asked: what that hook writes is not relied on."""
import importlib.util
import os
from pathlib import Path

import pytest
from tests.helpers.facts import Facts

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def load(name):
    spec = importlib.util.spec_from_file_location(f"emporia_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sf, plugin_mark = load("session_facts"), load("plugin_mark")
rt = sf.relay_turn
MEMORY = ("_origin", "_kind", "_owner", "_children", "_looked", "_ended", "_stamped")


def reload():
    """What a plugin reload leaves: the files, not the memory."""
    for name in MEMORY:
        getattr(rt, name).clear()
    sf._started.clear()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    sf.use(Facts(object()))
    reload()
    yield
    reload()


@pytest.mark.parametrize("origin,label", [("relay", "relay"), ("rounds", "rounds"), ("guest", "guest")])
def test_compaction_keeps_the_label_when_no_call_brought_it_back(origin, label):
    rt._note_turn("old", origin, "someone")
    reload()
    sf.post_compaction(session_id="new", old_session_id="old")          # no pre_tool_call ran since the reload
    assert rt.autonomous_kind("new", guest=True) == label


def test_a_review_of_the_compacted_session_stays_fenced():
    rt._note_turn("old", "relay", "someone")
    reload()
    sf.post_compaction(session_id="new", old_session_id="old")
    sf._facts["fork_origin"] = lambda: sf.REVIEW_FORK
    try:
        assert sf.pre_tool_call(tool_name="memory", session_id="new") is not None
    finally:
        sf._facts.clear()


def test_compaction_never_brings_back_a_persons_label():
    rt._note_turn("old", "person", "me")
    reload()
    sf.post_compaction(session_id="new", old_session_id="old")
    assert not rt.person_turn("new") and not rt._kind


def test_the_mark_comes_with_the_first_call_that_reaches_the_hook():
    mark = plugin_mark.Mark(rt)
    tool = rt.TOOL_PREFIX + "status"
    assert not plugin_mark.stands(rt.turn_table.read(rt.data_dir()), os.getpid())
    mark.pre_tool_call(tool_name=tool)                                  # the earlier calls were refused elsewhere
    assert plugin_mark.stands(rt.turn_table.read(rt.data_dir()), os.getpid())


def test_the_entry_of_a_compacted_turn_ends_with_the_turn():
    """Duet C: left under the old id it stayed live for twenty minutes after the turn, and narrowed the person's next one."""
    rt._note_turn("old", "relay", "someone")
    sf.post_compaction(session_id="new", old_session_id="old")
    turns = rt.turn_table.read(rt.data_dir())["turns"]
    assert "old" not in turns and turns["new"]["origin"] == "relay" and turns["new"]["sender"] == "someone"
    rt._restamp("old", "relay")                                         # a late call under the old id
    rt._end_turn("new")
    assert not rt.turn_table.read(rt.data_dir())["turns"]


def test_a_compacted_turn_never_takes_the_place_of_a_narrower_entry():
    now = __import__("time").time()
    data = {"turns": {"old": {"origin": "person", "at": now}, "new": {"origin": "relay", "at": now}}}
    rt.turn_table.move(data, "old", "new")
    assert data["turns"]["new"]["origin"] == "relay"
    data = {"turns": {"old": {"origin": "relay", "at": now}, "new": {"origin": "person", "at": now}}}
    rt.turn_table.move(data, "old", "new")
    assert list(data["turns"]) == ["new"] and data["turns"]["new"]["origin"] == "relay"

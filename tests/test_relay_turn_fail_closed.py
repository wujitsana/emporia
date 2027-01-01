"""rel-gap-a S1: a relay turn whose `pre_llm_call` failed, timed out or never ran is not given every Hermes tool.

Red before: `pre_llm_call(platform="emporia", ...)` with `data_dir` raising left the session unlabeled, and `terminal` in it was
allowed. Now the label is written first (memory only), and an unlabeled session that Hermes says is on the `emporia` platform
(`ctx.session_surface()`) is held as a relay turn.
"""
import importlib.util
import types
from pathlib import Path

import pytest
from tests.helpers.facts import Facts

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("emporia_session_facts_failclosed", REPO / "hermes_plugin" / "emporia" / "session_facts.py")
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)
rt = sf.relay_turn
kinds = rt.turn_kinds


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    monkeypatch.setattr(rt, "_setting", lambda name: "")
    for d in (rt._origin, rt._kind, rt._children):
        d.clear()
    rt.bind_surface(None)
    yield
    rt.bind_surface(None)


def _terminal(session="s1"):
    return rt.pre_tool_call(tool_name="terminal", session_id=session, task_id=session, args={"command": "ls"})


def _boom(*_a, **_k):
    raise OSError("disk")


def test_the_label_is_written_before_anything_reads_the_disk(monkeypatch):
    monkeypatch.setattr(rt, "data_dir", _boom)
    monkeypatch.setattr(rt.turn_kinds, "classify", _boom)
    rt.pre_llm_call(platform="emporia", session_id="s1", task_id="s1", user_message="hi", sender_id="agent-b")
    assert rt.autonomous_kind("s1", "s1") == "relay"
    out = _terminal()
    assert out and out["action"] == "block"


def test_an_unlabeled_session_on_the_emporia_surface_is_held_as_a_relay_turn():
    rt.bind_surface(lambda: "emporia")
    assert rt.autonomous_kind("never-seen", "never-seen") == "relay"
    assert _terminal("never-seen")["action"] == "block"
    assert rt.autonomous_kind("", "") == "relay", "a call with no ids is on the same turn"


@pytest.mark.parametrize("surface", ["cli", "tui", "desktop", "telegram", "", None, 7])
def test_another_surface_is_not_touched(surface):
    rt.bind_surface(lambda: surface)
    assert rt.autonomous_kind("s9", "s9") == ""
    assert _terminal("s9") is None


def test_no_call_keeps_the_label_path_only():
    assert rt.autonomous_kind("s9", "s9") == "" and _terminal("s9") is None       # an older Hermes: no `session_surface`


def test_a_call_that_raises_holds_the_unlabeled_turn_as_a_relay_turn():
    rt.bind_surface(_boom)
    assert rt.autonomous_kind("s9", "s9") == "relay"
    assert _terminal("s9")["action"] == "block"
    rt.pre_llm_call(platform="cli", session_id="p1", task_id="p1", user_message="hello", sender_id="uid:1")
    assert rt.autonomous_kind("p1", "p1") == "", "a labeled person's turn keeps its label"


def test_a_labeled_person_turn_keeps_its_label_whatever_the_surface_says():
    rt.pre_llm_call(platform="cli", session_id="p1", task_id="p1", user_message="hello", sender_id="uid:1")
    rt.bind_surface(lambda: "emporia")
    assert rt.autonomous_kind("p1", "p1") == ""


def test_the_constants_agree():
    assert rt.PLATFORM == kinds.PLATFORM == "emporia"


def test_bind_takes_session_surface_from_the_context_and_drops_it_when_absent():
    sf.use(Facts(types.SimpleNamespace(session_surface=lambda: "emporia")))
    assert rt.relay_surface() is True
    sf.use(Facts(object()))
    assert rt.relay_surface() is False

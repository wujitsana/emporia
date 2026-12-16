"""rel-inl2 item 5 (review should-fix): after sealed text, every call that sends or saves words where nobody can check who reads
them asks in the person's own turn and is refused in any other turn (unattended or a guest's). `EMPORIA_DESKTOP_AFTER_RELAY=allow`
does not lift it (it is about relay words, not sealed text); only `EMPORIA_SEALED_OUTFLOW=open` does.

Red at 8217b57b: other MCP servers' tools, `delegate_task`, `hermes send` and a script that opens a socket were free; the
messaging tools were lifted by `allow`; a guest's turn was asked instead of refused.
"""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import pytest

from emporia import autonomy

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
spec = importlib.util.spec_from_file_location("emporia_desktop_guard_sinks", PLUGIN / "desktop_guard.py")
dg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dg)
rt = dg.relay_turn

LABEL = {"readers": ["f"], "places": ["dm:t1"], "more": False, "n": 2}
SETTINGS: dict[str, str] = {}

SINKS = [("mcp__notes__add", {"text": "x"}), ("delegate_task", {"goal": "summarize"}),
         ("terminal", {"command": "hermes send telegram:1 'hello'"}),
         ("terminal", {"command": "python3 -c \"import urllib.request as u; u.urlopen('http://x.test')\""}),
         ("execute_code", {"code": "import socket\ns = socket.socket()\ns.connect(('x.test', 80))"}),
         ("memory", {"action": "add", "text": "t"}), ("send_message", {"target": "telegram:1", "message": "hi"}),
         ("message_agent", {"message": "hi"}), ("discord", {"action": "send_message"}),
         # Hermes's own tools that send text to another service or to whoever reads the board (red at aeca9272: free)
         ("image_generate", {"prompt": "a fox"}), ("mixture_of_agents", {"user_prompt": "summarize"}),
         ("kanban_comment", {"task_id": "t_1", "body": "notes"}),
         # the rest of Hermes's free-text tools (red at d8889403: free). To whoever reads the board:
         ("kanban_complete", {"summary": "done"}), ("kanban_block", {"reason": "stuck"}),
         ("kanban_request_review", {"summary": "ready"}), ("kanban_request_changes", {"reason": "fix X"}),
         ("kanban_heartbeat", {"note": "halfway"}), ("kanban_attach", {"filename": "a.txt", "content_base64": "aGk="}),
         ("kanban_attach_url", {"url": "https://example.com/a.pdf"}),
         # to another service:
         ("text_to_speech", {"text": "read this aloud"}),
         ("vision_analyze", {"image_url": "https://example.com/a.png", "question": "what does it say"}),
         ("x_search", {"query": "what are people saying"}),
         # rel-gap-a S3 (red before: free): the video tools and the two preview tools hand their text to another service
         ("video_analyze", {"video_url": "https://example.com/a.mp4", "question": "what happens"}),
         ("video_generate", {"prompt": "a fox runs"}),
         ("drive_preview", {"action": "type", "ref": "e3", "text": "typed words"}),
         ("desktop_preview", {"action": "open", "url": "https://example.com/", "label": "page"})]
LOCAL = [("terminal", {"command": "git fetch origin && ls -la"}), ("read_file", {"path": "/tmp/x"}),
         ("kanban_heartbeat", {"task_id": "t_1"}), ("kanban_show", {"task_id": "t_1"}),
         ("mcp__emporia__post", {"text": "x"}), ("terminal", {"command": "python3 -c 'print(1)'"})]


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


def _pre(tool, args, sid="s1"):
    return dg.pre_tool_call(tool_name=tool, session_id=sid, task_id=sid, args=args)


@pytest.mark.parametrize("tool,args", SINKS)
def test_the_persons_chat_that_holds_sealed_text_is_asked(tool, args):
    _entry("s1", LABEL)
    out = _pre(tool, args)
    assert out and dg._verdict.is_ask(out) and "sealed" in out["message"], tool


@pytest.mark.parametrize("tool,args", SINKS)
@pytest.mark.parametrize("kind", ["rounds", "relay", "guest"])
def test_any_turn_but_the_persons_is_refused(tool, args, kind):
    rt._kind["s2"] = kind
    _entry("s2", LABEL, origin=kind)
    out = _pre(tool, args, "s2")
    assert out and out["action"] == "block" and "sealed" in out["message"], (tool, kind)


@pytest.mark.parametrize("tool,args", SINKS)
def test_the_desktop_after_relay_switch_does_not_lift_it(tool, args):
    SETTINGS["EMPORIA_DESKTOP_AFTER_RELAY"] = "allow"
    _entry("s1", LABEL)
    out = _pre(tool, args)
    assert out and dg._verdict.is_ask(out), tool
    rt._kind["s2"] = "rounds"
    _entry("s2", LABEL, origin="rounds")
    assert _pre(tool, args, "s2")["action"] == "block"


@pytest.mark.parametrize("tool,args", SINKS)
def test_only_the_sealed_outflow_switch_lifts_it(tool, args):
    SETTINGS["EMPORIA_SEALED_OUTFLOW"] = "open"
    _entry("s1", LABEL)
    assert _pre(tool, args) is None, tool


@pytest.mark.parametrize("tool,args", SINKS + LOCAL)
def test_a_chat_that_holds_nothing_is_never_asked(tool, args):
    _entry("s1")
    assert _pre(tool, args) is None, tool


@pytest.mark.parametrize("tool,args", LOCAL)
def test_a_local_call_is_free_after_sealed_text(tool, args):
    _entry("s1", LABEL)
    assert _pre(tool, args) is None, tool


def test_a_guest_turn_is_never_asked_where_the_guest_could_answer():
    rt._kind["g1"] = "guest"
    _entry("g1", LABEL, origin="guest")
    for tool, args in [("web_search", {"query": "x"}), ("terminal", {"command": "curl https://x.test"})] + SINKS:
        out = _pre(tool, args, "g1")
        assert out and out["action"] == "block", tool

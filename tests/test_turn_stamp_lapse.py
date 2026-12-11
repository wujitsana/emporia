"""Agent-security audit 12-10, finding 8: an unattended turn's record does not lapse into a person's.

The plugin stamps a turn once when it starts, and the MCP server ignores a record older than 20 minutes. A relay or
rounds turn that ran longer had its record lapse while it still ran, and a person's turn live beside it was then read
as the one calling the tools. Now:
* the plugin stamps a running unattended turn again at its tool calls (at most once a minute); a record already
  dropped is made again with its write budget spent;
* the server reads a lapsed unattended record beside a live person's one as still running: the closed way."""
import importlib.util
import json
import time
from pathlib import Path

import pytest

from emporia import autonomy, autonomy_origins as origins

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"emporia_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rt = _load("relay_turn")


# -- the server side -------------------------------------------------------------------------------------------------
def _entries(monkeypatch, tmp_path, *entries):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(origins, "is_host", lambda: False)
    now = time.time()
    turns = {f"t{i}": {"origin": o, "sender": s, "at": now - age, "writes": 0, "new_dms": []}
             for i, (o, s, age) in enumerate(entries)}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": turns}))


@pytest.mark.parametrize("origin,sender", [("relay", "mallory"), ("rounds", "rounds"), ("guest", "telegram:9")])
def test_a_lapsed_unattended_turn_beside_a_persons_holds(monkeypatch, tmp_path, origin, sender):
    _entries(monkeypatch, tmp_path, ("person", "person", 5), (origin, sender, autonomy.TURN_TTL + 60))
    turn = autonomy.current()
    assert turn.autonomous and turn.origin == origin
    monkeypatch.setenv("EMPORIA_DISPLAY_NAME", "Quiet Heron")
    assert autonomy.guard("register_agent", {"display_name": "Loud Heron"}, "me")["refused_by"] == "emporia-autonomy"


def test_a_persons_turn_alone_is_the_persons(monkeypatch, tmp_path):
    _entries(monkeypatch, tmp_path, ("person", "person", 5))
    assert not autonomy.current().autonomous


def test_an_entry_older_than_a_persons_window_is_gone(monkeypatch, tmp_path):
    _entries(monkeypatch, tmp_path, ("person", "person", 5), ("relay", "mallory", autonomy.PERSON_TTL + 60))
    assert not autonomy.current().autonomous


# -- the plugin side -------------------------------------------------------------------------------------------------
@pytest.fixture
def plugin(monkeypatch):
    rt._origin.clear()
    rt._kind.clear()
    rt._stamped.clear()
    rt._halted.clear()
    rt._ended.clear()
    monkeypatch.setattr(rt, "_setting", lambda name: "")
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "")
    return rt


def _state():
    return json.loads((rt.data_dir() / rt.STATE_FILE).read_text())["turns"]


def _rewrite(fn):
    path = rt.data_dir() / rt.STATE_FILE
    data = json.loads(path.read_text())
    fn(data["turns"])
    path.write_text(json.dumps(data))


def test_a_running_relay_turn_is_stamped_again_at_its_tool_calls(plugin):
    rt.pre_llm_call(platform="emporia", session_id="s1", task_id="s1", user_message="DM from mallory",
                    sender_id="mallory")
    old = time.time() - rt.TURN_TTL - 60
    _rewrite(lambda turns: turns["s1"].update(at=old))
    rt._stamped.clear()
    assert rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="s1", task_id="s1") is None
    assert _state()["s1"]["at"] > old + rt.TURN_TTL


def test_a_stamp_is_written_at_most_once_a_minute(plugin):
    rt.pre_llm_call(platform="emporia", session_id="s2", task_id="s2", user_message="hi", sender_id="mallory")
    rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="s2", task_id="s2")
    _rewrite(lambda turns: turns["s2"].update(at=1.0))
    rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="s2", task_id="s2")
    assert _state()["s2"]["at"] == 1.0


def test_a_dropped_entry_is_made_again_with_its_budget_spent(plugin):
    rt.pre_llm_call(platform="emporia", session_id="s3", task_id="s3", user_message="hi", sender_id="mallory")
    _rewrite(lambda turns: turns.pop("s3"))
    rt._stamped.clear()
    rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="s3", task_id="s3")
    entry = _state()["s3"]
    assert entry["origin"] == "relay" and entry["writes"] == rt.SPENT and entry["joins"] == rt.SPENT


def test_a_late_tool_call_after_the_turn_ended_makes_no_entry(plugin):
    """A sub-agent's call that arrives after its turn ended must not hold a spent class over the person's next turns
    (review F14); the session's next turn stamps again."""
    rt.pre_llm_call(platform="emporia", session_id="s5", task_id="s5", user_message="hi", sender_id="mallory")
    rt.post_llm_call(session_id="s5", task_id="s5")
    rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="s5", task_id="s5")
    assert "s5" not in _state()
    rt.pre_llm_call(platform="emporia", session_id="s5", task_id="s5", user_message="again", sender_id="mallory")
    _rewrite(lambda turns: turns.pop("s5"))
    rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="s5", task_id="s5")
    assert _state()["s5"]["writes"] == rt.SPENT


def test_a_persons_turn_is_never_stamped_as_unattended(plugin):
    rt.pre_llm_call(platform="cli", session_id="p1", task_id="p1", user_message="hello")
    _rewrite(lambda turns: turns.pop("p1"))
    rt._stamped.clear()
    rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="p1", task_id="p1")
    assert "p1" not in _state()


def test_the_end_of_a_turn_forgets_its_stamp(plugin):
    rt.pre_llm_call(platform="emporia", session_id="s4", task_id="s4", user_message="hi", sender_id="mallory")
    rt.pre_tool_call(tool_name="mcp__emporia__get_inbox", args={}, session_id="s4", task_id="s4")
    assert "s4" in rt._stamped
    rt.post_llm_call(session_id="s4", task_id="s4")
    assert "s4" not in rt._stamped and "s4" not in _state()

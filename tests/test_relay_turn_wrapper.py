"""A `tool_call` (Hermes's Tool Search wrapper) in a relay-started turn is judged by the tools it names."""
import json

import pytest

from tests.test_relay_turn import SIDE_EFFECTING, _start, fresh, rt  # noqa: F401  (fresh is an autouse fixture)


def _wrapped(*calls):
    return {"calls": [{"name": n, "arguments": a} for n, a in calls]}


def test_a_wrapped_call_to_an_out_of_scope_tool_is_refused_naming_that_tool():
    _start("emporia")
    out = rt.pre_tool_call(tool_name="tool_call", args=_wrapped(("write_file", {"path": "x"})),
                           session_id="s1", task_id="s1")
    assert out["action"] == "block" and "`write_file`" in out["message"] and "`tool_call`" not in out["message"]
    legacy = rt.pre_tool_call(tool_name="tool_call", args={"name": "terminal", "arguments": "{}"},
                              session_id="s1", task_id="s1")
    assert legacy["action"] == "block" and "terminal" in legacy["message"]


def test_a_wrapped_batch_is_refused_when_any_one_call_is_out_of_scope():
    _start("emporia")
    ok = rt.pre_tool_call(tool_name="tool_call", session_id="s1", task_id="s1",
                          args=_wrapped(("mcp__emporia__get_inbox", {}), ("mcp__emporia__send_dm", {"to": "b"})))
    assert ok is None, "an all-Emporia batch is Hermes's to run (it asks this hook again for each call)"
    mixed = rt.pre_tool_call(tool_name="tool_call", session_id="s1", task_id="s1",
                             args=_wrapped(("mcp__emporia__get_inbox", {}), ("delegate_task", {})))
    assert mixed["action"] == "block" and "`delegate_task`" in mixed["message"]


def test_a_wrapped_in_scope_call_with_bad_arguments_is_left_to_hermes_own_error():
    _start("emporia")
    for bad in ("{not json", [1, 2], 7):
        args = {"calls": [{"name": "mcp__emporia__send_dm", "arguments": bad}]}
        assert rt.pre_tool_call(tool_name="tool_call", args=args, session_id="s1", task_id="s1") is None
    out = rt.pre_tool_call(tool_name="tool_call", session_id="s1", task_id="s1",
                           args={"calls": [{"name": "terminal", "arguments": "{not json"}]})
    assert out["action"] == "block" and "terminal" in out["message"]     # out of scope: refused for the tool


@pytest.mark.parametrize("args", [None, "x", {}, {"calls": []}, {"calls": "nope"}, {"calls": [3]},
                                  {"calls": [{"arguments": {}}]}, {"name": "tool_call"},
                                  {"calls": [{"name": "tool_call", "arguments": {}}]}])
def test_an_unreadable_wrapper_is_refused_with_a_message_that_says_so(args):
    _start("emporia")
    out = rt.pre_tool_call(tool_name="tool_call", args=args, session_id="s1", task_id="s1")
    assert out == {"action": "block", "message": rt.WRAPPER_UNREADABLE}
    assert "nothing ran" in out["message"] and "can change this machine" not in out["message"]


def test_no_out_of_scope_tool_ever_passes_through_a_wrapper():
    _start("emporia")
    for tool in SIDE_EFFECTING:
        for args in (_wrapped((tool, {})), {"name": tool}, {"calls": json.dumps([{"name": tool, "arguments": {}}])},
                     _wrapped(("mcp__emporia__get_inbox", {}), (tool, {})), _wrapped((tool.upper(), {}))):
            out = rt.pre_tool_call(tool_name="tool_call", args=args, session_id="s1", task_id="s1")
            assert out and out["action"] == "block", (tool, args)


def test_a_wrapper_outside_a_relay_started_turn_is_left_alone():
    assert rt.pre_tool_call(tool_name="tool_call", args=_wrapped(("terminal", {})), session_id="never-seen") is None

"""Between `hermes_sdk`'s hooks and this plugin's hook bodies: event objects in, result records out.

The bodies keep taking keyword arguments and answering with a `verdict` dict, a string (a rewritten tool result) or None.
`wrap` gives each one the shape the SDK calls, `handler(ctx, event)`, unannotated: the SDK refuses annotations that are not its own. Nothing here imports `hermes_sdk`: the plugin also
loads on a Hermes without it, so the caller hands in the result records (`types`, with the SDK's names: `ToolBlock`,
`RequestApproval`, `BlockTurn`, `ReplaceResult`).

Only None, or what a hook is known to answer, passes. Any other verdict, an event that cannot be read and a body that
raises refuse: the call or the turn is blocked, the tool result withheld. The hooks that only observe answer nothing.

Self-contained: imports nothing from Emporia but `verdict` (loaded as a package module or a bare file).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

try:
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_verdict", _Path(__file__).with_name("verdict.py"))
    _verdict = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_verdict)

#: Each hook this plugin registers, with the event fields its bodies are given (the SDK's names, which are Hermes's
#: keyword arguments).
_TURN = ("session_id", "task_id", "turn_id", "model", "platform", "user_message", "conversation_history")
_CALL = ("tool_name", "args", "task_id", "session_id", "tool_call_id", "turn_id", "api_request_id", "conversation_id")
_CHILD = ("parent_session_id", "parent_turn_id", "child_session_id", "child_role")
FIELDS = {
    "pre_tool_call": _CALL,
    "transform_tool_result": (*_CALL, "result", "duration_ms", "status", "error_type", "error_message"),
    "pre_llm_call": (*_TURN, "is_first_turn", "parent_session_id", "sender_id"),
    "post_llm_call": (*_TURN, "assistant_response"),
    "post_compaction": ("session_id", "old_session_id", "kind", "reason"),
    "subagent_start": (*_CHILD, "parent_subagent_id", "child_subagent_id", "child_goal"),
    "subagent_stop": (*_CHILD, "child_summary", "child_status", "duration_ms"),
}
WITHHELD = "Emporia could not check this tool's answer, so it is withheld."
#: A verdict no hook answers: what a failed translation is given.
_UNKNOWN = object()


def _plain(value: Any) -> Any:
    """`value` as the plain JSON data Hermes's own hooks carry. The bodies look only inside a real `dict` or `list`, so a
    read-only or lazy container would pass them unread; what is no JSON value raises."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise TypeError("not JSON data")
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, memoryview)):
        return [_plain(v) for v in value]
    raise TypeError("not JSON data")


def kwargs_of(hook: str, event: Any) -> dict:
    """The keyword arguments of `hook` for one event. A field that is absent or None is left to the body's default; a
    tool call without its name or arguments raises, and so do arguments that are not JSON data."""
    out = {name: value for name in FIELDS[hook] if (value := getattr(event, name, None)) is not None}
    if hook == "pre_tool_call" and not (isinstance(out.get("tool_name"), str) and out["tool_name"]
                                        and isinstance(out.get("args"), Mapping)):
        raise TypeError("not a tool call that can be judged")
    if "args" in out:
        out["args"] = _plain(out["args"])
    return out


def _said(verdict: Any, key: str) -> str:
    value = verdict.get(key)
    return value if isinstance(value, str) else ""


def result_of(hook: str, verdict: Any, types: Any) -> Any:
    """The SDK's answer for a body's verdict."""
    if hook == "pre_tool_call":
        if verdict is None:
            return None
        message = _said(verdict, "message") if isinstance(verdict, dict) else ""
        if message and _verdict.is_ask(verdict) and _said(verdict, "rule_key"):
            return types.RequestApproval(message=message, rule_key=verdict["rule_key"])
        return types.ToolBlock(message=message if message and _verdict.is_block(verdict) else _verdict.UNREADABLE)
    if hook == "pre_llm_call":
        if verdict is None:
            return None
        message = _said(verdict, "message") if _verdict.is_block(verdict) else ""
        return types.BlockTurn(message=message or _verdict.UNREADABLE)
    if hook == "transform_tool_result":
        if verdict is None:
            return None
        return types.ReplaceResult(text=verdict if isinstance(verdict, str) else WITHHELD)
    if hook not in FIELDS:
        raise KeyError(hook)
    return None


def wrap(hook: str, body: Any, types: Any, facts: Any):
    """`body` as an SDK handler of `hook`; `facts` (`session_facts.SdkFacts`) reads this call's context while it runs."""
    if hook not in FIELDS:
        raise KeyError(hook)

    def handler(ctx, event):
        try:
            with facts.during(ctx):
                return result_of(hook, body(**kwargs_of(hook, event)), types)
        except Exception:  # noqa: BLE001 — what could not be translated or judged is refused
            return result_of(hook, _UNKNOWN, types)
    return handler

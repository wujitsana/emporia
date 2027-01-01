"""`hermes_sdk`'s event objects to the hook bodies' arguments, and their verdicts back to the SDK's result records."""
import ast
import dataclasses
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def load(name):
    spec = importlib.util.spec_from_file_location(f"emporia_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hooks, sf = load("sdk_hooks"), load("session_facts")
V = hooks._verdict


def record(name, **fields):
    return dataclasses.make_dataclass(name, [(k, str, dataclasses.field(default=v)) for k, v in fields.items()], frozen=True)


#: Stand-ins of the SDK's result records, with their field names.
T = SimpleNamespace(ToolBlock=record("ToolBlock", message=""), RequestApproval=record("RequestApproval", message=None, rule_key=None),
                    BlockTurn=record("BlockTurn", message=""), ReplaceResult=record("ReplaceResult", text=""))
CTX = SimpleNamespace(session=SimpleNamespace(turn_origin="delegation_result"))
REFUSED = {"pre_tool_call": T.ToolBlock(V.UNREADABLE), "pre_llm_call": T.BlockTurn(V.UNREADABLE),
           "transform_tool_result": T.ReplaceResult(hooks.WITHHELD), "post_llm_call": None, "post_compaction": None,
           "subagent_start": None, "subagent_stop": None}

#: One event of each hook, as the SDK names its fields.
EVENTS = {
    "pre_tool_call": {"tool_name": "terminal", "args": {"command": "ls"}, "task_id": "t1", "session_id": "s1",
                      "tool_call_id": "c1", "turn_id": "u1", "api_request_id": "a1", "conversation_id": "v1"},
    "transform_tool_result": {"tool_name": "terminal", "args": {}, "result": "out", "session_id": "s1", "status": "ok"},
    "pre_llm_call": {"session_id": "s1", "task_id": "t1", "platform": "cli", "model": "m", "user_message": "hi",
                     "conversation_history": [], "is_first_turn": False, "parent_session_id": "p1", "sender_id": "x"},
    "post_llm_call": {"session_id": "s1", "task_id": "t1", "assistant_response": "done"},
    "post_compaction": {"session_id": "s2", "old_session_id": "s1"},
    "subagent_start": {"parent_session_id": "s1", "child_session_id": "k1", "child_goal": "g"},
    "subagent_stop": {"parent_session_id": "s1", "child_session_id": "k1", "child_status": "completed"},
}

#: (hook, what a body answers, what the SDK is given)
VERDICTS = [
    ("pre_tool_call", None, None),
    ("pre_tool_call", V.block("no"), T.ToolBlock("no")),
    ("pre_tool_call", V.ask("sure?", "k1"), T.RequestApproval("sure?", "k1")),
    *[("pre_tool_call", v, REFUSED["pre_tool_call"]) for v in (
        V.block(""), V.ask("", "k"), V.ask("m", ""), {"action": "allow"}, {"action": "modify", "args": {}},
        {"message": "no"}, {}, False, True, "", "block", [], 0)],
    ("pre_llm_call", None, None),
    ("pre_llm_call", V.block("held"), T.BlockTurn("held")),
    *[("pre_llm_call", v, REFUSED["pre_llm_call"]) for v in (
        V.block(""), V.ask("m", "k"), {"context": "more"}, {}, "text", False)],
    ("transform_tool_result", None, None),
    ("transform_tool_result", "clean", T.ReplaceResult("clean")),
    ("transform_tool_result", "", T.ReplaceResult("")),
    *[("transform_tool_result", v, REFUSED["transform_tool_result"]) for v in ({}, V.block("no"), False, 1, b"x")],
    *[(hook, None, None) for hook in ("post_llm_call", "post_compaction", "subagent_start", "subagent_stop")],
]


def test_every_registered_hook_is_translated():
    registered = set(re.findall(r'register_hook\("([a-z_]+)"', (PLUGIN / "__init__.py").read_text()))
    assert registered == set(hooks.FIELDS) == set(EVENTS) == set(REFUSED) == {hook for hook, *_ in VERDICTS}


@pytest.mark.parametrize("hook,verdict,answer", VERDICTS)
def test_a_verdict_becomes_the_sdks_record(hook, verdict, answer):
    got = hooks.result_of(hook, verdict, T)
    assert got == answer and type(got) is type(answer)


@pytest.mark.parametrize("hook", sorted(EVENTS))
def test_an_event_becomes_the_bodys_arguments(hook):
    seen = {}

    def body(**kwargs):
        seen.update(kwargs, origin=facts.session().turn_origin)

    facts = sf.SdkFacts()
    event = SimpleNamespace(**EVENTS[hook], present=frozenset(), empty_ids=frozenset())
    assert hooks.wrap(hook, body, T, facts)(CTX, event) is None
    assert seen == {**EVENTS[hook], "origin": "delegation_result"}
    with pytest.raises(LookupError):                                   # the context ends with the call
        facts.session()


def test_a_none_field_is_left_to_the_bodys_default():
    event = SimpleNamespace(session_id=None, task_id="t1", old_session_id=None)
    assert hooks.kwargs_of("post_compaction", event) == {}
    assert hooks.kwargs_of("post_llm_call", event) == {"task_id": "t1"}


@pytest.mark.parametrize("hook", sorted(EVENTS))
def test_a_body_that_raises_is_refused(hook):
    def body(**_):
        raise RuntimeError("broken")

    assert hooks.wrap(hook, body, T, sf.SdkFacts())(CTX, SimpleNamespace(**EVENTS[hook])) == REFUSED[hook]


@pytest.mark.parametrize("event", [SimpleNamespace(), SimpleNamespace(tool_name="", args={}), SimpleNamespace(tool_name="terminal"),
                                   SimpleNamespace(tool_name="terminal", args="ls"), None])
def test_a_tool_call_that_cannot_be_read_is_blocked_unjudged(event):
    handler = hooks.wrap("pre_tool_call", lambda **_: None, T, sf.SdkFacts())
    assert handler(CTX, event) == REFUSED["pre_tool_call"]


def test_an_unknown_hook_is_no_hook():
    with pytest.raises(KeyError):
        hooks.wrap("on_session_end", lambda **_: None, T, sf.SdkFacts())
    with pytest.raises(KeyError):
        hooks.result_of("on_session_end", None, T)


def test_the_module_does_not_import_the_sdk():
    tree = ast.parse((PLUGIN / "sdk_hooks.py").read_text())
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not [n for n in names if n.startswith(("hermes", "gateway", "agent", "tools"))]


def test_arguments_reach_the_key_guard_as_plain_data_whatever_container_carries_them():
    """The guard looks only inside a real dict or list: a read-only view of the same call is refused like the call itself."""
    from types import MappingProxyType

    from hermes_plugin.emporia import guard_judge, session_facts
    command = "cat ~/.hermes/keys/alpha.json"
    assert guard_judge.judge("terminal", {"command": command}), "the plain call is refused"
    assert guard_judge.judge("terminal", MappingProxyType({"command": command})) is None, "why the copy is needed"

    def body(tool_name="", args=None, **_):
        return guard_judge.judge(tool_name, args)
    handler = hooks.wrap("pre_tool_call", body, T, session_facts.SdkFacts())
    ctx = SimpleNamespace(session=SimpleNamespace())
    for args in (MappingProxyType({"command": command}), {"command": (command,)}, {"deep": MappingProxyType({"command": command})}):
        assert isinstance(handler(SimpleNamespace(tool_name="terminal", args=args), ctx), T.ToolBlock), args


@pytest.mark.parametrize("value", [b"ls", {"ls"}, object()])
def test_arguments_that_are_no_json_data_are_refused(value):
    with pytest.raises(TypeError):
        hooks.kwargs_of("pre_tool_call", SimpleNamespace(tool_name="terminal", args={"command": value}))

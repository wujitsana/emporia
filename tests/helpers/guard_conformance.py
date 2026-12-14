"""The neutral guard entry (`emporia guard check`) against the Hermes hook, row by row over the guard corpus.

Three passes (`tests/test_guard_conformance.py`):

1. the same call, two entries: the Hermes hook (`key_guard.pre_tool_call`) and `emporia.guard.check.judge` on the same call in
   Hermes's names, anchored at the same world's profile: equal action and equal message, every row ("one core");
2. the same call in another host's names (Claude Code's): every row whose tool has a twin goes through `check.run` in that
   host's JSON and must answer as pass 1 did ("the map loses nothing");
3. the same call against an agent directory (the profile's keys folder named by `--dir`): rows about the keys give the same
   action; every other difference is a line of `tests/corpus/guard/any-host-differences.json`, reviewed with the corpus.

The functions here only compute: the test asserts, and `scripts`-style probes print the numbers.
"""
from __future__ import annotations

import json
import os
from typing import Any

from emporia.guard import check, core, hosts
from tests.helpers import guard_corpus as gc

#: Hermes tool name -> (Claude Code name, {guard argument: Claude Code argument}); tools with no twin are left out of pass 2.
TWINS: dict[str, tuple[str, dict[str, str]]] = {
    "terminal": ("Bash", {}),
    "read_file": ("Read", {"path": "file_path"}),
    "write_file": ("Write", {"path": "file_path"}),
    "edit": ("Edit", {"path": "file_path"}),
    "search_files": ("Grep", {}),
}
DIFFERENCES = gc.CORPUS / "any-host-differences.json"
RANK = {"allow": 0, "approve": 1, "block": 2}


def hermes_verdict(guard, home: str, tool: str, args: dict[str, Any]) -> tuple[str, str]:
    """(action, message hash) of the Hermes hook, the person's turn."""
    os.environ["HERMES_HOME"] = home
    action, mhash, _key = gc.verdict_of(guard, tool, args)
    return action, mhash


def rules_like(guard) -> Any:
    """The neutral entry's rule modules, set up as the test's guard is (the suite's stand-in for what is Emporia's own tool)."""
    rules = core.load()
    shipped = getattr(getattr(guard, "_common", None), "_is_own_tool_shipped", None)
    if shipped is not None:
        rules.key_guard.is_own_tool = shipped
    return rules


def neutral_verdict(rules, home: str, tool: str, args: dict[str, Any], dirs: tuple[str, ...] = (),
                    unattended: bool = False) -> tuple[str, str]:
    """(action, message hash) of `check.judge`, anchored at a Hermes profile (`dirs` empty) or at agent directories."""
    os.environ["HERMES_HOME"] = home
    try:
        v = check.judge(rules, hosts.GENERIC, tool, dict(args), dirs, unattended)
    except Exception:  # noqa: BLE001 - the hook turns an exception into a block
        return "block", "raised"
    return {"ask": "approve"}.get(v.outcome, v.outcome), gc.message_hash(v.message)


def claude_code_payload(tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The call as Claude Code's hook would hand it, or None when the tool has no twin there."""
    twin = TWINS.get(tool)
    if twin is None:
        return None
    name, rename = twin
    return {"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": {rename.get(k, k): v for k, v in args.items()}}


def claude_code_verdict(home: str, payload: dict[str, Any], dirs: tuple[str, ...] = (), turn: str = "person") -> tuple[str, str]:
    """(action, message hash) of `check.run` on that payload (the claude-code format, read back)."""
    os.environ["HERMES_HOME"] = home
    argv = ["--host", "claude-code", "--turn", turn]
    for d in dirs:
        argv += ["--dir", d]
    code, out, _err = check.run(argv, json.dumps(payload))
    if not out:
        return "allow", gc.message_hash(None)
    body = json.loads(out)["hookSpecificOutput"]
    return {"deny": "block", "ask": "approve"}[body["permissionDecision"]], gc.message_hash(body["permissionDecisionReason"])


def rule_name(rules: Any, mhash: str, action: str) -> str:
    """The rule id whose message has this hash ("" for an allow; "other" for a message no rule id names)."""
    if action == "allow":
        return ""
    return next((rid for rid, text in rules.verdict.MESSAGES.items() if gc.message_hash(text) == mhash), "other")


def differences() -> list[dict[str, Any]]:
    """The reviewed classes of difference in pass 3: what the Hermes hook said, what the agent-directory entry says, and why."""
    return json.loads(DIFFERENCES.read_text())


def difference_class(rules: Any, hermes: tuple[str, str], agent: tuple[str, str]) -> tuple[str, str, str, str]:
    """(hermes action, hermes rule, agent-directory action, agent-directory rule) of one differing row."""
    return hermes[0], rule_name(rules, hermes[1], hermes[0]), agent[0], rule_name(rules, agent[1], agent[0])

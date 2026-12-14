"""The neutral guard entry says what the Hermes hook says (rel-any, S3): three passes over the guard corpus.

See `tests/helpers/guard_conformance.py`. Pass 1 is the claim "one core", pass 2 "the host's tool names lose nothing", pass 3 "an
agent directory is guarded as the keys folder of a Hermes profile is, and every other difference is reviewed".
"""
from __future__ import annotations

import os

import pytest
from tests.helpers import guard_conformance as gx, guard_corpus as gc
from tests.helpers.plugin import PLUGIN

from emporia.guard import check, core, hosts


@pytest.fixture(scope="module")
def rows(tmp_path_factory):
    """(home, id, tool, args) for every corpus row that does not walk the disk."""
    worlds = gc.build_worlds(tmp_path_factory.mktemp("conformance"))
    return gc.calls_for([t for t in gc.all_templates() if not t["walks"]], worlds)


@pytest.fixture(scope="module")
def both(rows):
    """The Hermes hook's guard and the neutral entry's rules, set up the same way."""
    old = {k: os.environ.pop(k, None) for k in ("EMPORIA_KEYS_DIR",)}
    os.environ["EMPORIA_NO_DOTENV"] = "1"
    guard = gc.load_guard_dir(PLUGIN, "emporia_conformance_head")
    shipped = getattr(getattr(guard, "_common", None), "_is_own_tool_shipped", None)
    if shipped is not None:
        guard.is_own_tool = shipped
    yield guard, gx.rules_like(guard)
    for k, v in old.items():
        if v is not None:
            os.environ[k] = v


@pytest.fixture(scope="module")
def hermes(rows, both):
    guard, _ = both
    return {key: gx.hermes_verdict(guard, home, tool, args) for home, key, tool, args in rows}


def test_pass_1_same_call_two_entries_equal_action_and_message(rows, both, hermes):
    _, rules = both
    differ = [(key, hermes[key], gx.neutral_verdict(rules, home, tool, args)) for home, key, tool, args in rows
              if gx.neutral_verdict(rules, home, tool, args) != hermes[key]]
    assert len(rows) > 4000
    assert not differ, differ[:10]


def test_pass_2_the_same_call_in_claude_codes_names_answers_the_same(rows, hermes):
    twinned = [(home, key, tool, args) for home, key, tool, args in rows if tool in gx.TWINS]
    assert len(twinned) > 1000
    differ = []
    for home, key, tool, args in twinned:
        got = gx.claude_code_verdict(home, gx.claude_code_payload(tool, args))
        if got != hermes[key]:
            differ.append((key, hermes[key], got))
    assert not differ, differ[:10]


def test_pass_3_an_agent_directory_is_guarded_as_a_keys_folder_and_every_difference_is_reviewed(rows, both, hermes):
    _, rules = both
    listed = gx.differences()
    unreviewed, stale, seen = [], [], set()
    for home, key, tool, args in rows:
        keys = os.path.join(home, "home", ".hermes", "keys")
        got = gx.neutral_verdict(rules, home, tool, args, dirs=(keys,))[0]
        if got != hermes[key][0]:
            seen.add(key)
            row = listed.get(key)
            if row is None or (row["hermes"], row["agent_dir"]) != (hermes[key][0], got):
                unreviewed.append((key, hermes[key][0], got))
    stale = [k for k in listed if k not in seen]
    assert not unreviewed, unreviewed[:10]
    assert not stale, stale[:10]


def test_nothing_is_stricter_than_hermes_for_the_same_call_except_the_hosts_own_config_rows(rows, both, hermes):
    """Autonomy stays maximal: in an agent directory, a call the Hermes hook allows or asks is not blocked, unless it names a
    file of the host's own config (the reviewed rows say so)."""
    stricter = [k for k, r in gx.differences().items() if gx.RANK[r["agent_dir"]] > gx.RANK[r["hermes"]] and r.get("why") != "host config"]
    assert not stricter, stricter[:10]


# -- the ask-to-block step, apart: the Hermes side takes it from the turn table, the neutral side from the wiring ----------
@pytest.mark.parametrize("turn,command,want", (
    ("person", "emporia wallet limits probe", "ask"), ("unattended", "emporia wallet limits probe", "deny"),
    ("person", "emporia rounds on probe", "deny"), ("unattended", "emporia rounds on probe", "deny")))
def test_the_turn_kind_maps_a_question_as_the_hermes_hook_does(tmp_path, turn, command, want):
    import json
    keys = tmp_path / "probe-keys"
    keys.mkdir()
    call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
    _code, out, _ = check.run(["--host", "claude-code", "--dir", str(keys), "--turn", turn], json.dumps(call))
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == want


def test_a_self_answering_permission_mode_only_narrows_a_person_turn(tmp_path):
    import json
    keys = tmp_path / "probe-keys"
    keys.mkdir()
    for mode, want in (("default", "ask"), ("bypassPermissions", "deny"), ("dontAsk", "deny")):
        call = {"tool_name": "Bash", "tool_input": {"command": "emporia wallet limits probe"}, "permission_mode": mode}
        _code, out, _ = check.run(["--host", "claude-code", "--dir", str(keys), "--turn", "person"], json.dumps(call))
        assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == want, mode


def test_the_rule_files_are_complete_and_load_with_no_hermes():
    import ast
    import sys
    folder = core.rules_dir()
    needed = set(core.GUARD_FILES)
    assert all((folder / f).is_file() for f in needed)
    seen = {"key_guard.py", "desktop_guard.py", "relay_turn.py", "verdict.py", "guard_facts.py"}
    todo = list(seen)
    while todo:
        tree = ast.parse((folder / todo.pop()).read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                names = [node.module] if node.module else [a.name for a in node.names]
            for n in names:
                if (folder / f"{n}.py").is_file() and f"{n}.py" not in seen:
                    seen.add(f"{n}.py")
                    todo.append(f"{n}.py")
    assert not {f for f in seen if f not in needed}, "a rule file the guard imports is missing from core.GUARD_FILES"
    core.load()
    assert not [m for m in sys.modules if m.split(".")[0] in ("hermes_cli", "gateway")]
    assert hosts.get("claude-code") is not None

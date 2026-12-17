"""Hermes 1.0.4's new commands against the policy table, and the script that re-records the tree after the update.

The recorded tree (`hermes_tree.json`) is from Hermes 1.0.0. A gateway on 1.0.4 builds the live tree, and a command or an option
the table does not list asks, so nothing new is a door. The additions below are the audit's AST walk of every `add_parser` and
`add_argument` of v1.0.0 against v1.0.4 (`research/audit-hermes-1.0.4-fable.md`, 4.3); the rows that classify them are the key
guard's (`hermes_policy`). Until a tree recorded from 1.0.4 stands in the repo, this puts the additions into the 1.0.0 one."""
from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def tree():
    return load_plugin_module("hermes_tree", "emporia_tree_{name}")


@pytest.fixture()
def policy(tree, monkeypatch):
    monkeypatch.setitem(sys.modules, "emporia_hermes_tree", tree)
    return load_plugin_module("hermes_policy", "emporia_policy_mod_{name}")


def _with_104(root: dict) -> dict:
    """The recorded tree with what 1.0.4 adds: `connector-transfer`, `gateway run --listen`, the options of `uninstall` for a
    source install, and `worktree prune --emergency`."""
    new = copy.deepcopy(root)
    top = new["s"]
    top["connector-transfer"] = {"o": {}}
    top["gateway"]["s"]["run"]["o"]["--listen"] = 1
    top["uninstall"]["o"].update({"--migrate-from-source": 1, "--keep-checkout": 0, "--force-stop": 0, "--json": 0,
                                  "--inspect-source-migration": 1, "--running-app-path": 1, "--bundle-version": 1,
                                  "--bundle-commit": 1, "--bundle-commit-date": 1, "--no-reregister-service": 0})
    prune = top["worktree"].setdefault("s", {}).setdefault("prune", {"o": {}})
    prune["o"]["--emergency"] = 0
    return new


def _before_104(root: dict) -> dict:
    """The recorded tree without what 1.0.4 added (the record is from a later Hermes, which has them)."""
    old = copy.deepcopy(root)
    top = old["s"]
    top.pop("connector-transfer", None)
    top["gateway"]["s"]["run"]["o"].pop("--listen", None)
    for name in ("--migrate-from-source", "--keep-checkout", "--force-stop", "--json", "--inspect-source-migration",
                 "--running-app-path", "--bundle-version", "--bundle-commit", "--bundle-commit-date", "--no-reregister-service"):
        top["uninstall"]["o"].pop(name, None)
    top["worktree"].get("s", {}).get("prune", {}).get("o", {}).pop("--emergency", None)
    return old


def _classify(tree, policy, root, line):
    return policy.classify(tree.read(line.split(), root))


def test_the_1_0_4_additions_are_never_free_and_a_new_command_is_seen_by_the_table_check(tree, policy):
    root = _with_104(tree.recorded())
    assert tree.plausible(root)
    # Once a row classifies `connector-transfer` (the key guard's, PERSON: its path is on standard input) this list is empty;
    # until then it is the one command the policy test would name.
    assert set(policy.unclassified(root)) <= {("connector-transfer",)}
    for line in ("connector-transfer", "gateway run --listen 0.0.0.0:9119", "worktree prune --emergency",
                 "uninstall --migrate-from-source /tmp/x", "uninstall --force-stop --json"):
        verdict = _classify(tree, policy, root, line)
        assert verdict.cls in (policy.ASK, policy.PERSON), (line, verdict)


def test_a_tree_from_the_new_hermes_would_not_hide_a_command_the_old_one_has(tree):
    recorded = tree.recorded()
    assert not set(tree.paths(recorded)) - set(tree.paths(_with_104(recorded)))


# -- the re-record script's diff ---------------------------------------------------------------------------------------------
def _script():
    spec = importlib.util.spec_from_file_location("record_hermes_tree", ROOT / "scripts" / "record_hermes_tree.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_diff_names_the_commands_and_options_a_hermes_adds_or_drops(tree):
    script = _script()
    old = _before_104(tree.recorded())
    new = _with_104(old)
    diff = script.diff_trees(old, new)
    assert diff["commands_added"] == [("connector-transfer",)]
    assert diff["options_added"][("gateway", "run")] == ["--listen"]
    assert "--migrate-from-source" in diff["options_added"][("uninstall",)]
    assert diff["options_added"][("worktree", "prune")] == ["--emergency"]
    assert not diff["commands_dropped"] and not diff["options_dropped"] and not diff["arity_changed"]
    back = script.diff_trees(new, old)
    assert back["commands_dropped"] == [("connector-transfer",)] and back["options_dropped"][("gateway", "run")] == ["--listen"]
    assert script.diff_trees(old, old) == {"commands_added": [], "commands_dropped": [], "options_added": {}, "options_dropped": {},
                                           "arity_changed": {}}


def test_an_option_whose_arity_changed_is_reported(tree):
    script = _script()
    old = tree.recorded()
    new = copy.deepcopy(old)
    flag = next(iter(old["s"]["gateway"]["s"]["run"]["o"]))
    new["s"]["gateway"]["s"]["run"]["o"][flag] = 2 if old["s"]["gateway"]["s"]["run"]["o"][flag] != 2 else 1
    assert script.diff_trees(old, new)["arity_changed"][("gateway", "run")] == [flag]

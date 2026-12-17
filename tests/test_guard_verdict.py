"""`verdict.py` is the one home of the guards' outcomes (design 2.1.4, slice S1).

* no verdict literal (`{"action": "block" | "approve" | "allow", ...}`) and no comparison with one stands in the plugin
  outside `verdict.py` (the ratchet is at zero);
* every message of the key guard family is the text it was at the 2.1.3 candidate, byte for byte (a hash of each is
  recorded in `tests/corpus/guard/messages-2.1.3.json`);
* the three recipes of an ask key are unchanged (a person's stored "always" answer is keyed by them);
* the one `safe_hook` answers a block that says the guard could not read the call.
"""
from __future__ import annotations

import ast
import hashlib
import json

import pytest
from tests.helpers.guard_corpus import CORPUS, message_hash
from tests.helpers.plugin import PLUGIN, load_plugin_module

WORDS = {"block", "approve", "allow"}
#: The old constant (module.NAME in `messages-2.1.3.json`) -> the rule id that holds its text now.
IDS = {
    "key_guard.BLOCKED": "keys.read", "key_guard_hermes.KEYS": "keys.read", "key_guard.PERSON_ONLY": "emporia.person_only",
    "key_guard.HOME_RELAY": "relay.home", "key_guard.PLUGIN_OFF": "plugin.off", "key_guard.CONFIG_DOOR": "hermes.config_door",
    "key_guard.PERSON_SETTING": "setting.person", "key_guard.UNATTENDED_CONFIG": "unattended.config",
    "key_guard.WAKE_SETTING": "setting.wake", "key_guard.ROUNDS_SETTING": "setting.rounds",
    "key_guard.TURN_TOOLS": "setting.turn_tools", "key_guard.RELAY_OPEN": "relay.open", "key_guard.JOBS_FILE": "place.jobs_file",
    "key_guard.APPROVE_JOB": "job.change", "key_guard.JOB_OUTSIDE": "job.outside", "key_guard.APPROVE_DISPATCH": "code.dispatch",
    "key_guard.APPROVE": "emporia.sensitive", "key_guard.RELAY_CONTROL": "emporia.relay_control", "key_guard.NOT_ASKED": "not_asked",
    "key_guard_config.CONFIG_UNCHECKED": "config.unchecked", "key_guard_hermes.SECRETS": "secrets.read",
    "key_guard_hermes.PLUGIN_FILES": "plugin.files", "key_guard_hermes.EMPORIA_SERVER": "hermes.own_server",
    "key_guard_hermes.YOLO": "hermes.yolo", "key_guard_hermes.APPROVE_CHILD": "hermes.child_turn", "key_guard_hermes.APPROVE_UNKNOWN": "hermes.unknown_call",
    "key_guard_hermes.CRON_SCRIPTS": "cron.scripts", "key_guard_hermes.DATA_FOLDER": "place.data",
    "key_guard_hermes.CONFIG_EDITOR": "hermes.config_editor", "_common.UNREADABLE": "unreadable",
}


@pytest.fixture(scope="module")
def verdict():
    return load_plugin_module("verdict", "emporia_verdict_test")


def _plugin_sources():
    return [p for p in sorted(PLUGIN.glob("*.py")) if p.name != "verdict.py"]


def literals_outside_verdict() -> list[str]:
    """Dict displays holding an "action" key with a verdict word, and comparisons of a verdict word."""
    found = []
    for path in _plugin_sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values, strict=True):
                    if isinstance(k, ast.Constant) and k.value == "action" and isinstance(v, ast.Constant) and v.value in WORDS:
                        found.append(f"{path.name}:{node.lineno}")
            elif isinstance(node, ast.Compare) and any(isinstance(c, ast.Constant) and c.value in WORDS
                                                       for c in [node.left, *node.comparators]):
                if "action" in ast.unparse(node):
                    found.append(f"{path.name}:{node.lineno}")
    return found


def test_the_ratchet_no_verdict_literal_stands_outside_verdict_py():
    assert literals_outside_verdict() == []


def test_the_ratchet_sees_a_literal_when_there_is_one(tmp_path, monkeypatch):
    """Seen red: the scan reads a source folder, so a literal planted in a copy of it is found."""
    (tmp_path / "x.py").write_text('def f():\n    return {"action": "block", "message": "m"}\n', encoding="utf-8")
    monkeypatch.setitem(globals(), "PLUGIN", tmp_path)
    assert literals_outside_verdict() == ["x.py:2"]


def test_every_message_is_the_text_the_2_1_3_candidate_had(verdict):
    recorded = json.loads((CORPUS / "messages-2.1.3.json").read_text(encoding="utf-8"))
    assert set(recorded) == set(IDS)
    for name, rule_id in IDS.items():
        assert message_hash(verdict.text(rule_id)) == recorded[name], name


def test_person_stops_are_rule_ids_not_message_text(verdict):
    assert set(verdict.MESSAGES) >= verdict.PERSON_STOPS
    assert verdict.is_person_stop(verdict.block(verdict.text("setting.wake")))
    assert not verdict.is_person_stop(verdict.block(verdict.text("keys.read")))
    assert not verdict.is_person_stop(verdict.ask(verdict.text("job.change"), "k"))


def test_the_ask_key_recipes_are_unchanged(verdict):
    args = {"b": [1, "x"], "a": {"n": 1}}
    assert verdict.digest_args(args) == hashlib.sha256(repr(sorted((k, repr(v)) for k, v in args.items())).encode()).hexdigest()[:16]
    # 2.1.3 (a security change, the one reason a recipe changes): the exact text, every character, so two scripts that differ
    # only in spacing are two answers (a newline after a #, Python's indentation); lines are joined by NUL, which no path holds
    assert verdict.digest_text(" a  b\n c ") == hashlib.sha256(b" a  b\n c ").hexdigest()[:16]
    assert verdict.digest_text(" a  b\n c ") != verdict.digest_text("a b c")
    assert verdict.digest_lines(["/p", "body"]) == verdict.digest_text("/p\0body")


def test_the_answers_keep_hermes_s_three_keys(verdict):
    assert verdict.block("m") == {"action": "block", "message": "m"}
    assert verdict.ask("m", "k") == {"action": "approve", "message": "m", "rule_key": "k"}
    assert verdict.ALLOW is None


def test_the_one_wrapper_turns_any_exception_into_the_guards_answer(verdict):
    boom = verdict.safe_hook(blocks=True)(lambda **k: 1 / 0)
    assert boom() == {"action": "block", "message": verdict.UNREADABLE}
    assert "could not read this call" in verdict.UNREADABLE
    assert verdict.safe_hook()(lambda **k: 1 / 0)() is None
    assert verdict.safe_hook(blocks=True)(lambda **k: {"ok": 1})() == {"ok": 1}


def test_no_other_module_defines_a_hook_wrapper():
    for path in _plugin_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert not [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "safe_hook"], path.name

"""The Hermes command policy: every `hermes ...` command class the guard answers, from the rows in
`tests/corpus/guard/policy.jsonl` (command, and what the person's own turn is answered: ALLOW, ASK or BLOCK).

* in the person's own turn each row gets its answer;
* in a turn that is not known to be the person's an ASK is a block (the question is not asked there), the rest as is.

The rows are data (not a guard test string file), so the guard corpus and its baselines are untouched by them.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

POLICY_ROWS = Path(__file__).resolve().parent / "corpus" / "guard" / "policy.jsonl"
WORD = {"allow": "ALLOW", "approve": "ASK", "block": "BLOCK"}


def _rows() -> list[dict]:
    return [json.loads(line) for line in POLICY_ROWS.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture(scope="module")
def guard():
    import os
    os.environ["EMPORIA_NO_DOTENV"] = "1"
    return load_plugin_module("key_guard", "emporia_policy_{name}")


def _alpha(root: Path) -> Path:
    """The active profile of the rows: `alpha`, which the rows with `-p alpha` name (another profile's `-p` asks)."""
    (root / "profiles" / "alpha").mkdir(parents=True)
    return root / "profiles" / "alpha"


def _answer(guard, row: dict, person: bool) -> str:
    guard._no_person = (lambda session_id, task_id: False) if person else (lambda session_id, task_id: True)
    out = guard.pre_tool_call(row["tool"], dict(row["args"])) or {}
    return WORD[out.get("action", "allow")]


def test_the_rows_are_many_and_cover_the_three_answers():
    rows = _rows()
    assert len(rows) > 250
    assert {r["expect"] for r in rows} == {"ALLOW", "ASK", "BLOCK"}
    assert len({r["id"] for r in rows}) == len(rows)


def test_each_command_gets_its_answer_in_the_persons_own_turn(guard, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(_alpha(tmp_path)))
    bad = [(r["args"]["command"], r["expect"], _answer(guard, r, True)) for r in _rows()
           if _answer(guard, r, True) != r["expect"]]
    assert not bad, (len(bad), bad[:12])


def test_in_a_turn_with_no_person_an_ask_is_a_block(guard, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(_alpha(tmp_path)))
    bad = [(r["args"]["command"], _answer(guard, r, False)) for r in _rows()
           if _answer(guard, r, False) != ("BLOCK" if r["expect"] == "ASK" else r["expect"])]
    assert not bad, (len(bad), bad[:12])

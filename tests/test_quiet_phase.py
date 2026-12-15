"""A question is never asked inside a quiet setup phase (`_phase` swaps stdout for a buffer; a question printed there
is hidden while `input()` waits on the terminal, so setup looks frozen). Two rules: setup asks first and works after
(the `_ask_*` helpers), and every function that reads an answer refuses to run inside a phase."""

from __future__ import annotations

import argparse
import ast
import importlib
from pathlib import Path

import pytest
import yaml

from emporia import cli, setup_choices as sc
from emporia.cli import common
from emporia.cli.common import QuestionInQuietPhase
from emporia.cli.setup import _phase

QUIET = argparse.Namespace(verbose=False)


def _profile(tmp_path: Path) -> Path:
    p = tmp_path / "profiles" / "alpha"
    p.mkdir(parents=True)
    (p / "config.yaml").write_text(yaml.dump({"display": {"skin": "x"}}))
    return p


@pytest.fixture
def terminal(monkeypatch):
    """A terminal with the person pressing Enter on every question; `typed` records what was asked of stdin."""
    typed: list[str] = []
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(common, "_TTY", True)
    monkeypatch.setattr(common, "_menus", lambda: None)
    monkeypatch.setattr("builtins.input", lambda prompt="": typed.append(prompt) or "")
    return typed


def test_each_setup_question_reaches_the_real_stdout(terminal, tmp_path, capsys):
    p = _profile(tmp_path)
    playbook = cli._ask_playbook(p, "", existing=False)
    wake = cli._ask_wake(p, "", existing=False)
    busy = cli._ask_busy_input(p, existing=False, fast=False)
    shown = capsys.readouterr().out
    for key in ("playbook", "wake", "busy_input"):
        assert sc.CHOICES[key].question in shown, f"the {key} question was not shown"
    assert len(terminal) == 3, "three questions read from the terminal"
    assert (playbook, wake, busy) == tuple(sc.CHOICES[k].default for k in ("playbook", "wake", "busy_input"))


def test_the_work_after_the_questions_runs_quietly_and_asks_nothing(terminal, tmp_path, capsys):
    p = _profile(tmp_path)
    picks = (cli._ask_playbook(p, "", False), cli._ask_wake(p, "", False), cli._ask_busy_input(p, False, False))
    terminal.clear()
    with _phase(QUIET, "setup work"):
        cli._setup_playbook(p, "alpha", picks[0], False)
        cli._setup_wake(p, "alpha", picks[1], False)
        cli._setup_busy_input(p, False, False, mode=picks[2])
    assert terminal == [], "nothing was read from the terminal inside the phase"
    assert yaml.safe_load((p / "config.yaml").read_text())["display"]["busy_input_mode"] == picks[2]
    assert "EMPORIA_PLAYBOOK" in (p / ".env").read_text()


@pytest.mark.parametrize("ask", [
    lambda: common.ask("Sure?", True),
    lambda: common.prompt("Name", "x"),
    lambda: common.choose("Pick", [("a", "A"), ("b", "B")]),
    lambda: common.choose_many("Pick some", [("a", "A")], {"a"}),
    lambda: common.choose_setting("wake"),
    lambda: common.ask_setting("signer"),
], ids=["ask", "prompt", "choose", "choose_many", "choose_setting", "ask_setting"])
def test_a_question_inside_a_phase_raises_and_the_phase_shows_what_failed(terminal, ask, capsys):
    with pytest.raises(QuestionInQuietPhase):
        with _phase(QUIET, "work"):
            ask()
    assert terminal == [], "input() was never reached"
    assert common.QUIET_STDOUT[0] is None, "the phase gave stdout back"
    assert "✗ work" in capsys.readouterr().out


def test_a_phase_that_ends_normally_clears_the_guard(terminal):
    with _phase(QUIET, "work"):
        pass
    assert common.ask("Sure?", True) is True


def test_no_phase_body_in_setup_calls_a_question():
    """The static half: a call to an asking helper written inside a `with _phase(...)` block (the dynamic half is the
    guard above, for a question reached through other calls)."""
    src = Path(importlib.import_module('emporia.cli.setup').__file__).read_text()
    asking = ("ask", "ask_setting", "choose", "choose_many", "choose_setting", "prompt", "prompt_cents", "input")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.With) and any("_phase" in ast.unparse(i.context_expr) for i in node.items):
            for call in (n for b in node.body for n in ast.walk(b) if isinstance(n, ast.Call)):
                name = ast.unparse(call.func)
                assert name not in asking and not name.startswith("_ask"), f"{name}() inside a quiet phase"

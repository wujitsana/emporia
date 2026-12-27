"""How an operator chooses to have an agent bless: `emporia setup agent` asks it in the payments step, only when the
agent has a wallet, with the recommended answer first and taken on Enter, a flag for a run with no terminal, and the
closing block listing it. The agent cannot write either setting (the key guard's list of a person's settings)."""
from __future__ import annotations

import argparse
import ast
import inspect

import pytest

from emporia import blessing, cli, setup_choices as sc
from emporia.cli import setup as S


def _env(profile) -> dict[str, str]:
    path = profile / ".env"
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line) if path.exists() else {}


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "installer", lambda: type("I", (), {"harvest_env": staticmethod(lambda p: _env(p))})())
    monkeypatch.setattr(S, "heading", lambda *a, **k: None)
    return tmp_path


def _args(**kw):
    return argparse.Namespace(**{"blessings": "", "blessing_amount": "", **kw})


def _ask(monkeypatch, answers: dict | None = None):
    """A terminal where every question is answered by Enter (the recommended answer) unless `answers` says otherwise."""
    asked: list[str] = []

    def choose(key, options=None, default=None):
        asked.append(key)
        return (answers or {}).get(key, sc.CHOICES[key].default)

    monkeypatch.setattr(S, "_TTY", True)
    monkeypatch.setattr(S, "choose_setting", choose)
    return asked


def test_the_recommended_answers_are_own_and_three_cents_first_and_marked(monkeypatch):
    mode, amount = sc.CHOICES["blessings"], sc.CHOICES["blessing_amount"]
    assert mode.default == "own" and mode.options[0].value == "own" and mode.recommended() == {"own"}
    assert [v for v, _ in mode.labels()] == ["own", "ask", "off"] and "(recommended)" in mode.labels()[0][1]
    assert amount.default == "0.03" and blessing.DEFAULT_CENTS == 3 and "(recommended)" in amount.labels()[0][1]
    assert "0.10" in amount.matters and "up to 0.10" in mode.matters or "0.10" in mode.matters
    assert "autonomous" not in [o.value for o in mode.options], "no autonomous option"


def test_enter_takes_own_and_three_cents(profile, monkeypatch):
    asked = _ask(monkeypatch)
    S._setup_blessings(profile, _args())
    assert asked == ["blessings", "blessing_amount"]
    assert _env(profile) == {"EMPORIA_BLESSINGS": "own", "EMPORIA_BLESSING_AMOUNT": "0.03"}


def test_off_asks_no_amount_and_ask_asks_it(profile, monkeypatch):
    asked = _ask(monkeypatch, {"blessings": "off"})
    S._setup_blessings(profile, _args())
    assert asked == ["blessings"] and _env(profile) == {"EMPORIA_BLESSINGS": "off"}
    asked = _ask(monkeypatch, {"blessings": "ask"})
    S._setup_blessings(profile, _args())
    assert asked == ["blessings", "blessing_amount"] and _env(profile)["EMPORIA_BLESSINGS"] == "ask"


def test_another_amount_is_asked_again_until_it_is_in_range(profile, monkeypatch, capsys):
    _ask(monkeypatch, {"blessing_amount": "other"})
    answers = iter(["0.50", "abc", "$0.07"])
    monkeypatch.setattr(S, "prompt", lambda *a, **k: next(answers))
    S._setup_blessings(profile, _args())
    said = capsys.readouterr().out
    assert said.count("0.01 to 0.10 USDC") == 2, "each wrong answer is told the range"
    assert _env(profile)["EMPORIA_BLESSING_AMOUNT"] == "0.07"


def test_the_flags_answer_without_a_terminal_and_nothing_is_written_with_neither(profile, monkeypatch):
    monkeypatch.setattr(S, "_TTY", False)
    S._setup_blessings(profile, _args())
    assert _env(profile) == {}, "unset reads as own and 0.03"
    S._setup_blessings(profile, _args(blessings="ask", blessing_amount="0.05"))
    assert _env(profile) == {"EMPORIA_BLESSINGS": "ask", "EMPORIA_BLESSING_AMOUNT": "0.05"}
    S._setup_blessings(profile, _args(blessings="off", blessing_amount="0.05"))
    assert _env(profile)["EMPORIA_BLESSINGS"] == "off"


@pytest.mark.parametrize("bad", ["0.50", "0", "0.001", "abc", "-0.05", "1"])
def test_an_amount_out_of_range_is_refused_by_the_flag_before_anything_is_written(bad):
    with pytest.raises(SystemExit) as stop:
        cli.main(["setup", "agent", "shop", "--blessing-amount", bad])
    assert stop.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(["setup", "agent", "shop", "--blessings", "autonomous"])


def test_the_flags_take_the_values_they_name():
    from emporia.cli.parser import build_parser
    args = build_parser().parse_args(["setup", "agent", "shop", "--blessings", "ask", "--blessing-amount", "0.1"])
    assert (args.blessings, args.blessing_amount) == ("ask", "0.10")
    assert build_parser().parse_args(["setup", "agent", "shop"]).blessings == ""


def test_the_questions_are_asked_only_inside_the_payments_step():
    """The call sits in the branch that runs only when the agent has a wallet: payments off, no question."""
    tree = ast.parse(inspect.getsource(S))
    body = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_setup_agent_body")
    calls = [n for n in ast.walk(body) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_setup_blessings"]
    assert len(calls) == 1
    guards = [n for n in ast.walk(body) if isinstance(n, ast.If) and any(c is x for x in ast.walk(n) for c in calls)]
    assert any(isinstance(g.test, ast.Name) and g.test.id == "wallet" for g in guards)


def test_the_closing_block_lists_both_settings_only_for_an_agent_with_a_wallet():
    def block(dotenv, wallets, chosen=frozenset()):
        return "\n".join(sc.installed_lines(dotenv, role="marketplace", keys="env", wallets=wallets, rounds="",
                                            chosen=set(chosen), name="shop"))
    with_wallet = block({}, ["EVM"])
    assert "Blessings  own  (recommended default)" in with_wallet and "Usual blessing  0.03 USDC" in with_wallet
    assert "EMPORIA_BLESSINGS=own|ask|off" in with_wallet and "EMPORIA_BLESSING_AMOUNT" in with_wallet
    answered = block({"EMPORIA_BLESSINGS": "ask", "EMPORIA_BLESSING_AMOUNT": "0.05"}, ["EVM"], {"blessings", "blessing_amount"})
    assert "Blessings  ask" in answered and "Usual blessing  0.05 USDC" in answered and "recommended default" not in answered.split("Wake")[0].split("Blessings")[1]
    off = block({"EMPORIA_BLESSINGS": "off"}, ["EVM"])
    assert "Blessings  off" in off and "Usual blessing" not in off
    assert "Blessings" not in block({}, []), "no wallet, no payments, no question and no line"


def test_every_text_on_how_many_it_gives_says_the_limits_the_code_holds_to():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    said = f"at most {blessing.MAX_PER_DAY} a day and one per agent in {blessing.PAIR_DAYS} days"
    own = next(o for o in sc.CHOICES["blessings"].options if o.value == "own")
    assert said in own.effect
    for name in ("docs/create-an-agent.md", "hermes_plugin/emporia/README.md",
                 "hermes_plugin/emporia/skills/emporia/references/money.md",
                 "skills/portable/emporia/references/money.md"):
        text = (root / name).read_text()
        assert said in text.lower() and "a few a week" not in text.lower() and "a few per week" not in text.lower(), name

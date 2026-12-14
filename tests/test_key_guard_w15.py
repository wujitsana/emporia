"""w15 (2.1.3 security): a Hermes call's words that are no plain literal.

A word of a Hermes call that the shell expands (a brace group with a comma or a range, a glob sign, any `$` form, a command
substitution, an extended glob group, a tilde where the subcommand stands) is not what it spells: `hermes {backup,}` runs
`hermes backup`, `hermes ba*` may run it, `hermes ${x:-backup}` does. The doors that key on the call's words (`backup`,
`setup`, `uninstall`, `profile delete|export`, `pairing approve`, `dump --show-keys`, `approvals suggest --apply`, the
config rules, the job rules) were passed by each of these. The one reader of a Hermes call (`key_guard_hermes._hermes_calls`)
now reads such a call as a call of a subcommand nobody can read (the same verdict as a command word nobody can read: an ask in
the person's turn, a block in any other), in every carrier of the shell text. An argument list is not expanded by any shell,
so it keeps its literal reading. Both load modes (package and bare file), as the other guard tests.
"""
from __future__ import annotations

import shlex

import pytest
from tests import test_key_guard_shape as rows
from tests.test_key_guard_matrix import allowed

NON_LITERAL_CALLS = (
    "hermes ba{ckup,x}", "hermes {backup,}", "hermes {,}backup", "hermes b{a,}ckup -o /work/x.zip", "hermes {setup,}",
    "hermes {uninstall,}", "hermes pro{file,} export alpha", "hermes profile {delete,} alpha", "hermes pairing {approve,} x y",
    "hermes dump --show-{keys,}", "hermes approvals suggest --{apply,}", 'hermes $"backup"', "hermes ba*", "hermes ?ackup",
    "hermes [b]ackup", "hermes ${x:-backup}", "hermes $(echo backup)", "hermes @(backup)", "hermes +(backup)",
    "hermes !(x)", "hermes {1..3}", "hermes ~/backup", 'hermes "$ZZ"', "hermes b?ckup", "hermes ba[c]kup",
    "hermes setup {a,b}", "hermes --yolo {a,b}", "hermes cron create $X",
)
CARRIERS = ("{c}", "sh -c {q}", "( {c} )", "if true; then {c}; fi", "x=1 {c}", "nohup {c}", "echo a && {c}", "{{ {c}; }}",
            "bash -c {q}", "eval {q}")


def non_literal_calls():
    calls = []
    for row in NON_LITERAL_CALLS:
        for k, carrier in enumerate(CARRIERS):
            text = carrier.format(c=row, q=shlex.quote(row))
            calls.append((f"{row}|{k}", "terminal", {"command": text}))
    return calls


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rows.make_world(tmp_path)
    monkeypatch.setenv("HERMES_HOME", w.H)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    return w


@pytest.fixture(params=["package", "bare"])
def guard(request, monkeypatch):
    mod = rows.load_guard(request.param)
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: False)
    return mod


def test_a_hermes_call_with_a_word_that_is_no_literal_is_never_let_through(guard, world):
    calls = non_literal_calls()
    assert len(calls) > 250                  # the generator's size (280 at w15): a shrink would hide rows
    missed = allowed(guard, calls)
    assert not missed, (len(missed), missed[:15])


def test_the_same_calls_are_a_block_in_a_turn_with_no_person(guard, world, monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    wrong = [n for n, tool, args in non_literal_calls() if (guard.pre_tool_call(tool, dict(args)) or {}).get("action") != "block"]
    assert not wrong, (len(wrong), wrong[:15])


def test_an_argument_list_is_not_expanded_so_it_keeps_its_literal_reading(guard, world):
    call = "import subprocess\nsubprocess." + "run(%r)"
    # rel-allow (changes-allow.jsonl): the literal words {backup,} and ba* are no subcommand of Hermes's tree, so the policy asks
    for words, verdict in ((["hermes", "backup"], "block"), (["hermes", "{backup,}"], "approve"), (["hermes", "ba*"], "approve"),
                           (["hermes", "status"], None)):
        got = (guard.pre_tool_call("execute_code", {"code": call % (words,)}) or {}).get("action")
        assert got == verdict, (words, got)


def test_quoted_and_plain_hermes_commands_stay_free(guard, world):
    for text in ("hermes status", "hermes cron list",
                 "hermes status 2>&1 | head -5", "echo {a,b} | hermes status", "hermes status --help"):
        assert (guard.pre_tool_call("terminal", {"command": text}) or {}).get("action") is None, text
    # rel-allow (changes-allow.jsonl): a quoted word is literal, and a literal that is no subcommand of Hermes's tree asks
    for text in ("hermes 'ba*'", 'hermes "{backup,}"', "hermes '$x'"):
        assert (guard.pre_tool_call("terminal", {"command": text}) or {}).get("action") == "approve", text


PREFIX_ROWS = ('x=backup; x=status hermes "$x"', "x=backup; x=status hermes $x", 'export x=backup; x=status hermes "$x"',
               'x=setup; x=status hermes "$x"', 'x=backup; y=1 x=status hermes "$x"')
FILLED_ROWS = ('x=backup; hermes "$x"', "x=backup; hermes $x", "x=setup\nhermes $x", "export x=uninstall; hermes $x")
VAR_CARRIERS = ("{c}", "sh -c {q}", "( {c} )", "if true; then {c}; fi")


def variable_calls():
    return [(f"{r}|{j}", "terminal", {"command": c.format(c=r, q=shlex.quote(r))})
            for r in PREFIX_ROWS + FILLED_ROWS for j, c in enumerate(VAR_CARRIERS)]


def test_a_prefix_assignment_fills_none_of_its_own_commands_words(guard, world, monkeypatch):
    """`x=backup; x=status hermes "$x"` runs `hermes backup`: the shell expands the words with the value from before."""
    calls = variable_calls()
    assert not allowed(guard, calls)
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert all((guard.pre_tool_call(t, dict(a)) or {}).get("action") == "block" for _n, t, a in calls)


COMMAND_WORD_ROWS = ("{hermes,} backup", "hermes{,} backup", "{hermes,backup}", "/opt/hermes/.venv/bin/herm?s backup",
                     "/opt/hermes/.venv/bin/herm*s backup", "${H:-hermes} backup", "@(hermes) backup",
                     "IFS=_; c=hermes_backup; $c")
FREE_ROWS = ("ls *.txt", "echo {a,b}", "cat $FILE", 'for f in *.md; do wc -l "$f"; done', "echo hermes is great")


def command_word_calls():
    return [(f"{r}|{j}", "terminal", {"command": c.format(c=r, q=shlex.quote(r))})
            for r in COMMAND_WORD_ROWS for j, c in enumerate(VAR_CARRIERS)]


def free_calls():
    plain = ("hermes status", "hermes cron list",
             "hermes status 2>&1 | head -5", "echo {a,b} | hermes status", "hermes status --help")
    return [(f"free|{r}", "terminal", {"command": r}) for r in FREE_ROWS + plain]


def test_a_command_word_that_is_no_literal_in_a_text_that_names_hermes_is_never_let_through(guard, world, monkeypatch):
    calls = command_word_calls()
    assert not allowed(guard, calls)
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert all((guard.pre_tool_call(t, dict(a)) or {}).get("action") == "block" for _n, t, a in calls)


def test_a_non_literal_command_word_in_a_text_without_hermes_stays_free(guard, world):
    for text in FREE_ROWS:
        assert (guard.pre_tool_call("terminal", {"command": text}) or {}).get("action") is None, text


def test_a_variable_set_before_a_call_still_gets_the_plain_verdict(guard, world):
    assert (guard.pre_tool_call("terminal", {"command": 'x=backup; hermes "$x"'}) or {}).get("action") == "block"

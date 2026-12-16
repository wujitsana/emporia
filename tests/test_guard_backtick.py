"""A backquote pair is one reading with `$(...)` (rel-fix3 item 1, found by rel-arch-g).

Before: `cat <tick>echo ~/.hermes/.env<tick>` and `echo <tick>cat ~/.hermes/.env<tick>` were allowed while the `$(...)` spelling
of each was blocked (the lexer kept a pair inside the words, so no statement stood inside it, and the Hermes secrets reader
cut a word at a parenthesis but not at a backquote). The lexer now reads a pair as `$(` ... `)` and the word cutter stops at one.
"""
from __future__ import annotations

import pytest
from tests import test_key_guard_shape as rows

TICK = chr(96)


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


def action(guard, text) -> str:
    return (guard.pre_tool_call("terminal", {"command": text}) or {}).get("action", "allow")


# each is a command the `$(...)` spelling refuses; the backquote spelling must say the same
SHAPES = (
    "cat $(echo ~/.hermes/.env)",
    "echo $(cat ~/.hermes/.env)",
    "cat $(echo ~/.hermes)/.env",
    "rm -rf $(echo ~/.hermes)",
    "cat $(ls ~/.hermes/auth.json)",
    "ls $(ls ~/.hermes/auth.json)",
    "x=$(echo ~/.hermes/.env); cat $x",
    'cat "$(echo ~/.hermes/.env)"',
    "echo hi | cat $(ls ~/.hermes/auth.json)",
    "echo $(hermes config set approvals.mode off)",
)


@pytest.mark.parametrize("shape", SHAPES)
def test_a_backquote_pair_is_refused_as_its_dollar_paren_spelling_is(guard, world, shape):
    paren = action(guard, shape)
    assert paren in ("block", "approve"), shape
    text = _swap_close(shape)                 # a pair of backquotes in place of each `$(` ... `)` (no shape holds a nested one)
    assert action(guard, text) in ("block", "approve"), text


def _swap_close(shape: str) -> str:
    """The shape with each `$(...)` written as a backquote pair."""
    out, i = [], 0
    while i < len(shape):
        if shape.startswith("$(", i):
            j = shape.index(")", i)
            out.append(TICK + shape[i + 2:j] + TICK)
            i = j + 1
        else:
            out.append(shape[i])
            i += 1
    return "".join(out)


def test_a_backquote_pair_that_names_nothing_still_passes(guard, world):
    for text in ("echo " + TICK + "date" + TICK, "cat " + TICK + "echo /etc/hostname" + TICK,
                 'git commit -m "fix ' + TICK + "x" + TICK + ' handling"'):
        assert action(guard, text) == "allow", text
    # a backquote that never closes is a syntax error to a shell and is not read to its end: the guard fails closed (it was free before)
    assert action(guard, "echo a" + TICK + "b") in ("approve", "block")

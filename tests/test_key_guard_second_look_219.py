"""The second look at the int-219 fixes (Fable, 12-14): `research/review-int-219-fixes-fable.md`, item by item.

N-1 a quoted or escaped parenthesis in a glued extended glob group, P-1 a Hermes command inside a compound or a wrapper,
S-1 door spellings, S-3 prose key paths, S-4 kanban, S-5 the second look on a wrapped call, S-2 time. Each section says
what the rows did before its fix (every one was allowed or unread).
"""
from __future__ import annotations

import pytest
from tests import test_key_guard_shape as rows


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


def refused(guard, tool, args) -> bool:
    return (guard.pre_tool_call(tool, dict(args)) or {}).get("action") in ("block", "approve")


# -- N-1: a quoted or escaped parenthesis in a glued group hides the rest of the command ----------------------------------
N1_WRAPPERS = ('echo +("(") ; {v} ; echo ")"', "echo +('(') ; {v} ; echo ')'", "echo +(\\() ; {v} ; echo ')'",
               'ls a("(") ; {v} ; echo ")"', 'echo +("(")\n{v}\necho ")"', 'echo +("(") ; {v} #)', "echo +(\"(\") ; {v} <<< ')'")
N1_VERBS = ("rm -rf {h}/cron/*", "rm -rf {h}/plugin-data/*", "rm -rf {h}/c*", "cd {h}/cron && rm -rf *", "truncate -s0 {h}/cron/*",
            "rm -rf {h}/cron", "mv {h}/cron {w}/x", "chmod -R 000 {h}/cron", "find {h}/cron -delete", "cp -r {w}/evil/. {h}/cron",
            "mv {w}/jobs {h}/cron", "tar xf {w}/e.tar -C {h}/cron", "rsync -a {w}/e/ {h}/cron/", "ln -sfn {w}/e {h}/cron",
            "rm -rf {h}/c?on", "cp {w}/j {h}/cron/", "install {w}/j {h}/cron")


@pytest.mark.parametrize("shopt", ("", "shopt -s extglob\n"))
@pytest.mark.parametrize("wrapper", N1_WRAPPERS)
@pytest.mark.parametrize("verb", N1_VERBS)
def test_n1_a_quoted_parenthesis_in_a_group_hides_nothing_behind_it(guard, world, verb, wrapper, shopt):
    """Red before the fix: these were allowed (the group was read to a matching count of parentheses, quotes ignored, and
    swallowed the command after it). Now the text is read both ways and what either names counts."""
    text = shopt + wrapper.format(v=verb.format(h=world.H, w=world.W))
    assert refused(guard, "terminal", {"command": text}), text


def test_n1_a_group_with_a_quoted_parenthesis_that_names_nothing_still_passes(guard, world):
    for text in ('shopt -s extglob\nls +("(") x', "echo +('(') ok", "ls +(a|b)", 'echo a("(")'):
        assert not refused(guard, "terminal", {"command": text}), text

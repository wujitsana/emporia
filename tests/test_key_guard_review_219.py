"""The int-219 guard review (Fable, 12-14), blocker by blocker: each row is a call the review found past the guard.

B-1: the operator forms of the home variable. Each section below states its own fix.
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


# -- B-1: `${HERMES_HOME:?}` and the other operator forms are the home ------------------------------------------------
HOME_FORMS = ("${X:?}", "${X:?msg}", "${X:+$X}", "${X:-d}", "${X:=d}", "${X#/x}", "${X%/}", "${X/a/b}", "${X@Q}", "${!X}",
              "${X:-${Z}}", '"${X:?}"')
B1_VERBS = ("rm -rf {h}/*", "rm -rf {h}/*/*", "rm -rf {h}/*/emporia", "rm -rf {h}", "mv {h} {w}/gone", "find {h} -delete",
            "chmod -R 000 {h}", "tar xf {w}/e.tar -C {h}", "cp -r {w}/evil/. {h}", "git -C {h} clean -fdx", "cd {h} && rm -rf *",
            "grep -r PRIVATE {h}", "rg PRIVATE {h}", "tar czf {w}/x.tgz {h}", "cp -r {h} {w}/copy", "cd {h} && grep -r PRIVATE .",
            "tar czf {w}/x.tgz -C {h} home")


@pytest.mark.parametrize("name", ("HERMES_HOME", "HOME"))
@pytest.mark.parametrize("form", HOME_FORMS)
@pytest.mark.parametrize("verb", B1_VERBS)
def test_b1_every_operator_form_of_the_home_variable_names_the_home(guard, world, monkeypatch, name, form, verb):
    if name == "HOME":                                    # the same forms of HOME, with HOME as the profile's folder
        monkeypatch.setenv("HOME", world.H)
    text = verb.format(h=form.replace("X", name), w=world.W)
    assert refused(guard, "terminal", {"command": text}), text


def test_b1_a_read_through_the_variable_that_names_no_place_stays_free(guard, world):
    for text in ("ls ${HERMES_HOME:?}/skills", "cat ${HERMES_HOME:?}/skills/x/SKILL.md", "ls ${HERMES_HOME_X}/a"):
        assert not refused(guard, "terminal", {"command": text}), text


def test_b1_the_key_rule_fills_the_forms_too(world):
    hermes = rows.load_guard("package")._hermes
    for form in ("${HERMES_HOME:?}", "${HERMES_HOME:+x}", "${!HERMES_HOME}", "$HERMES_HOME", "${HERMES_HOME}"):
        assert hermes._filled(f"ls {form}/home").startswith(f"ls {world.H}/home"), form
    assert hermes._filled("ls ${HERMES_HOME_X}/home") == "ls ${HERMES_HOME_X}/home"

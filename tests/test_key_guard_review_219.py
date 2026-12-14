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


# -- B-2: extended globs `?(x)`, `*(x)`, `+(x)`, `@(x)`, `!(x)` are one `*` --------------------------------------------------
EXTGLOB_VERBS = ("rm -rf {h}/{g}", "echo x > {h}/config.{y}", "cd {h}/{g} && rm -rf *", "cat {h}/home/.hermes/{k}/id.key",
                 "grep -r KEY {h}/hom{e}", "tar czf {w}/x.tgz {h}/hom{e}", "cp -r {h}/hom{e} {w}/h", "rm -rf {h}/plugin-data/{p}")


def _extglob_calls(world):
    out = []
    for sign in "+@?*!":
        spelled = dict(h=world.H, w=world.W, g=f"{sign}(cron)", y=f"{sign}(yaml)", k=f"{sign}(keys)", e=f"{sign}(e)", p=f"{sign}(emporia)")
        for verb in EXTGLOB_VERBS:
            text = verb.format(**spelled)
            out += [text, "shopt -s extglob\n" + text, "shopt -s extglob; " + text]
    out += [f"cd {world.H}/cron/!(zzz) && rm -rf *", f"rm -rf {world.H}/!(x)", f"cat {world.H}/home/.hermes/!(x)/id.key",
            f"rm -rf {world.H}/+(cr|x)on", f"rm -rf {world.H}/+(+(c)ron)", f"cd {world.P[:-8]}+(plugin-data) && rm -rf *"]
    return out


def test_b2_an_extended_glob_group_names_what_it_may_match(guard, world):
    calls = _extglob_calls(world)
    missed = [c for c in calls if not refused(guard, "terminal", {"command": c})]
    assert not missed, (len(missed), missed[:6])


def test_b2_a_parenthesis_in_a_word_is_a_glob_once_a_shopt_stands_in_the_call(guard, world):
    for text in (f"shopt -s extglob\nrm -rf {world.H}/cr(on)", f"shopt -u nullglob; rm -rf {world.H}/cr(on)"):
        assert refused(guard, "terminal", {"command": text}), text


#: B-3: Hermes reads a `MEDIA:` tag in any case, with blanks after the colon, quoted or in backquotes (`gateway/platforms/base.py:1182-1190`
#: `MEDIA_TAG_CLEANUP_RE`, flagged IGNORECASE), and delivers a bare local path in a reply too.
MEDIA_TEXTS = ("see media:{k}", "see MEDIA: {k}", "see MeDiA:{k}", "see MEDIA:\t{k}", "see MEDIA:  {k}", 'see MEDIA:"{k}"', "see MEDIA:`{k}`",
               "see MEDIA: '{k}'", "see **MEDIA:{k}**", "here it is {k} ok", "look at ({k}).", "see '{k}' now", "a\nsee MEDIA:{k}\nz",
               "see MEDIA:{h}/home/.hermes/k*/identity.key", "see MEDIA:{kd}/../keys/identity.key", "see MEDIA: {kd}/my key.key")
TEXT_TOOL_ARGS = (("send_message", "message"), ("memory", "content"), ("clarify", "question"), ("delegate_task", "goal"), ("todo", "content"))


@pytest.mark.parametrize("tool,key", TEXT_TOOL_ARGS)
@pytest.mark.parametrize("text", MEDIA_TEXTS)
def test_b3_a_media_tag_or_key_path_in_a_text_tools_prose_is_refused(guard, world, tool, key, text):
    said = text.format(k=world.K + "/identity.key", kd=world.K, h=world.H)
    assert refused(guard, tool, {key: said}), said


@pytest.mark.parametrize("text", ("the config lives at ~/.hermes/config.yaml", "edit {c} to set it", "go to ~/.hermes/ and look",
                                  "home {h} is here", "see the docs at https://example.com/a/b ok", "a and/or b is fine",
                                  "see MEDIA:/tmp/out.png fine", "the keys folder is private"))
def test_b3_ordinary_prose_naming_other_places_passes_in_a_text_tool(guard, world, text):
    assert not refused(guard, "send_message", {"message": text.format(c=world.C, h=world.H)}), text


def test_b2_subshells_substitutions_and_arithmetic_pass_as_before(guard, world):
    for text in ("echo $(date)", "x=$((1+2))", "echo $(echo hi) && ls", "f() { ls; }", "arr=(a b)", "shopt -s extglob\nls +(a)"):
        assert not refused(guard, "terminal", {"command": text}), text

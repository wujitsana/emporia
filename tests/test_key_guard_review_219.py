"""The int-219 guard review (Fable, 12-14), blocker by blocker: each row is a call the review found past the guard.

B-1 the operator forms of the home variable, B-2 extended globs, B-3 a MEDIA tag and path words in a text tool's prose, B-4 no hook
raises, S-5 a tool run through the registry, S-2 the plugin-server call that raises. Each section states its own fix.
"""
from __future__ import annotations

from pathlib import Path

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


def test_b1_the_key_rule_fills_the_forms_too(guard, world):
    # the parser reads each form as the home (or as not known, which is read as possibly the home): the keys folder under it is the keys
    for form in ("${HERMES_HOME:?}", "${HERMES_HOME:+x}", "${!HERMES_HOME}", "$HERMES_HOME", "${HERMES_HOME}"):
        out = guard.pre_tool_call("terminal", {"command": f"ls {form}/home/.hermes/keys"}) or {}
        assert out.get("action") == "block" and "keys" in out.get("message", ""), form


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
    # a group with its sign is a glob once a shopt stands in the call; a bare `cr(on)` is a syntax error in bash, extglob or not
    # (nothing on its line runs), which the parser reads as it is (the old text guard refused it on caution)
    for text in (f"shopt -s extglob\nrm -rf {world.H}/@(cr)on", f"shopt -u nullglob; rm -rf {world.H}/+(cr)on"):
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


#: B-4: no hook entry point of the plugin raises. A `pre_tool_call` answers a block that says the guard could not read the call;
#: the others do nothing.
def _hooks():
    """Every hook entry point the plugin registers, as (kind, function), from the registered code (the package)."""
    import importlib
    pkg = "hermes_plugin.emporia"
    mod = {name: importlib.import_module(f"{pkg}.{name}") for name in
           ("key_guard", "relay_turn", "desktop_guard", "money_guard", "session_facts", "turn_cap", "model_declare")}
    init = importlib.import_module(pkg)
    return [("pre_tool_call", mod["key_guard"].pre_tool_call), ("pre_tool_call", mod["relay_turn"].pre_tool_call),
            ("pre_tool_call", mod["desktop_guard"].pre_tool_call), ("pre_tool_call", mod["money_guard"].pre_tool_call),
            ("pre_tool_call", mod["session_facts"].pre_tool_call),
            ("pre_llm_call", mod["relay_turn"].pre_llm_call), ("pre_llm_call", mod["desktop_guard"].pre_llm_call),
            ("pre_llm_call", mod["session_facts"].pre_llm_call), ("pre_llm_call", mod["turn_cap"].pre_llm_call),
            ("pre_llm_call", mod["model_declare"].pre_llm_call), ("post_llm_call", mod["relay_turn"].post_llm_call),
            ("transform_tool_result", init.transform_tool_result), ("transform_tool_result", mod["desktop_guard"].transform_tool_result),
            ("post_compaction", mod["desktop_guard"].post_compaction), ("post_compaction", mod["session_facts"].post_compaction),
            ("subagent_start", init._subagent_start), ("subagent_stop", init._subagent_stop)]


class _Boom(dict):
    """An argument map every reading of which raises."""
    def _raise(self, *a, **k):
        raise RuntimeError("boom")
    get = items = keys = values = __iter__ = __getitem__ = __contains__ = __len__ = _raise


@pytest.mark.parametrize("kind,fn", _hooks(), ids=lambda v: v if isinstance(v, str) else f"{v.__module__.split('.')[-1]}.{v.__name__}")
def test_b4_a_hook_whose_body_raises_answers_a_block_or_nothing_and_never_raises(kind, fn):
    answer = fn(tool_name="terminal", args=_Boom(), result=_Boom(), session_id="s", task_id="t", platform=_Boom(),
                user_message=_Boom(), sender_id=_Boom(), parent_session_id=_Boom(), child_session_id=_Boom())
    if kind == "pre_tool_call" and answer is not None:
        assert answer.get("action") == "block"


def test_b4_the_wrapper_turns_any_exception_into_the_guards_answer():
    common = importlib_common()
    boom = common.safe_hook(blocks=True)(lambda **k: 1 / 0)
    assert boom() == {"action": "block", "message": common.UNREADABLE}
    assert "could not read this call" in common.UNREADABLE
    assert common.safe_hook()(lambda **k: 1 / 0)() is None
    assert common.safe_hook(blocks=True)(lambda **k: {"ok": 1})() == {"ok": 1}


def importlib_common():
    import importlib
    return importlib.import_module("hermes_plugin.emporia.verdict")


@pytest.mark.parametrize("command", ("rm -rf {P} /x\ud800", "ls /x\ud800; echo x > {C}", "emporia wallet mainnet on; ls /x\ud800"))
def test_b4_a_lone_surrogate_in_a_path_is_a_block_not_an_exception(guard, world, command):
    answer = guard.pre_tool_call("terminal", {"command": command.format(P=world.P, C=world.C)})
    assert (answer or {}).get("action") == "block"


def test_b4_a_surrogate_in_a_working_folder_or_a_file_tools_note_is_a_block(guard, world):
    assert (guard.pre_tool_call("terminal", {"command": f"rm -rf {world.P}", "workdir": "/x\ud800"}) or {}).get("action") == "block"
    answer = guard.pre_tool_call("write_file", {"path": world.C, "content": "approvals:\n  mode: off\n", "note": "/x\ud800"})
    assert (answer or {}).get("action") == "block"


def test_b4_seventy_thousand_brackets_in_a_tool_calls_calls_are_unreadable_not_a_crash():
    import importlib
    relay = importlib.import_module("hermes_plugin.emporia.relay_turn")
    assert relay._wrapped_calls({"calls": "[" * 70000}) is None
    assert relay._wrapped_calls({"calls": [{"name": "x", "arguments": "[" * 70000}]}) == [("x", None)]


def test_b2_subshells_substitutions_and_arithmetic_pass_as_before(guard, world):
    for text in ("echo $(date)", "x=$((1+2))", "echo $(echo hi) && ls", "f() { ls; }", "arr=(a b)", "shopt -s extglob\nls +(a)"):
        assert not refused(guard, "terminal", {"command": text}), text


# -- S-5: Hermes's tools called by name through the registry -----------------------------------------------------------------
DISPATCH_CALLS = (
    ("terminal", {"command": "python3 -c \"from tools.registry import registry; registry.dispatch('cronjob_manage', {'action': 'create'})\""}),
    ("terminal", {"command": "python3 -c \"import model_tools; model_tools.handle_function_call('cronjob', {'action': 'remove'})\""}),
    ("execute_code", {"code": "from tools.registry import registry\nregistry.dispatch(\"cronjob_manage\", {\"action\": \"create\"})"}),
    ("execute_code", {"code": "from tools.registry import registry\nregistry.dispatch('write_file', {'path': 'x', 'content': 'y'})"}),
    ("terminal", {"command": "python3 -c \"registry.get_entry('cronjob_manage').handler({})\""}),
)


@pytest.mark.parametrize("tool,args", DISPATCH_CALLS)
def test_s5_a_tool_run_by_name_through_the_registry_asks_the_person_and_is_a_block_in_any_other_turn(guard, world, monkeypatch, tool, args):
    assert (guard.pre_tool_call(tool, dict(args)) or {}).get("action") == "approve"
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert (guard.pre_tool_call(tool, dict(args)) or {}).get("action") == "block"


DOORS = ("hermes backup", "hermes backup -o {w}/b.zip", "hermes backup --quick", "hermes -p alpha backup", "hermes profile export alpha -o {w}/p.zip",
         "hermes profile import {w}/p.zip", "hermes dump --show-keys", "hermes pairing approve telegram ABC123", "hermes pairing revoke telegram 42",
         "hermes pairing clear-pending", "hermes approvals suggest --apply 3", "hermes webhook subscribe x", "hermes hooks revoke y",
         "python3 -m hermes_cli.main backup", "sh -c 'hermes pairing approve telegram ABC123'")
NOT_DOORS = ("hermes dump", "hermes pairing list", "hermes webhook list", "hermes hooks list", "hermes profile list")


@pytest.mark.parametrize("command", DOORS)
def test_door_the_person_only_hermes_commands_are_blocked_in_every_form(guard, world, command):
    answer = guard.pre_tool_call("terminal", {"command": command.format(w=world.W)}) or {}
    # The policy table over Hermes's own command tree gives these the person-command message; the config door's text is the older wording of
    # the same block (both say: only a person, in their own terminal).
    # (the person-command message is followed by the reason the table gives for the row, so it is matched by its start)
    assert answer.get("action") == "block" and (answer.get("message") == guard.CONFIG_DOOR
                                                or answer.get("message", "").startswith(guard.PERSON_COMMAND)), command


@pytest.mark.parametrize("command", NOT_DOORS)
def test_door_the_reading_forms_of_those_commands_pass(guard, world, command):
    assert not refused(guard, "terminal", {"command": command}), command


def test_door_approvals_suggest_is_person_only_whole_since_rel_pol(guard, world):
    # rel-pol (changes-allow.jsonl): the policy table puts every `hermes approvals ...` command in the person-only class
    assert (guard.pre_tool_call("terminal", {"command": "hermes approvals suggest"}) or {}).get("action") == "block"


def test_s5_code_that_dispatches_nothing_of_hermes_is_untouched(guard, world):
    for tool, args in (("terminal", {"command": "python3 -c \"print(1)\""}), ("execute_code", {"code": "events.dispatch('x')"})):
        assert not refused(guard, tool, args)


# -- S-2: Hermes's plugin-server call raising is a collision ------------------------------------------------------------------
@pytest.fixture(params=["package", "bare"])
def common(request, world, monkeypatch):
    import importlib
    from tests.helpers.plugin import load_plugin_module
    (Path(world.H) / "config.yaml").write_text("mcp_servers:\n  emporia:\n    command: emporia\n")
    mod = importlib.import_module("hermes_plugin.emporia._common") if request.param == "package" else load_plugin_module("_common")
    monkeypatch.setattr(mod, "is_own_tool", mod._is_own_tool_shipped)      # the test loader's prefix-only stand-in is not what is tested
    return mod


def _hermes_plugins(monkeypatch, call):
    import sys
    import types
    mod = types.ModuleType("hermes_cli.plugins")
    if call is not None:
        mod.get_portable_mcp_server_names_nowait = call
    monkeypatch.setitem(sys.modules, "hermes_cli", types.ModuleType("hermes_cli"))
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins", mod)


def test_s2_a_plugin_server_call_that_raises_leaves_no_tool_emporias(common, monkeypatch):
    def boom():
        raise RuntimeError("discovery failed")
    _hermes_plugins(monkeypatch, boom)
    assert not common.is_own_tool("mcp__emporia__whats_next")


@pytest.mark.parametrize("missing,own", [("hermes_cli", True), ("hermes_cli.plugins", True), ("httpx", False)])
def test_s2_no_hermes_leaves_the_config_check_and_a_broken_one_is_a_collision(common, monkeypatch, missing, own):
    import builtins
    real = builtins.__import__

    def without(name, *args, **kwargs):
        if name == "hermes_cli.plugins":
            raise ModuleNotFoundError(f"No module named {missing!r}", name=missing)
        return real(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", without)
    assert common.is_own_tool("mcp__emporia__whats_next") is own


def test_s2_a_normal_install_keeps_emporias_tools_and_a_hermes_without_the_call_does_not(common, monkeypatch):
    _hermes_plugins(monkeypatch, lambda: set())
    assert common.is_own_tool("mcp__emporia__whats_next")
    _hermes_plugins(monkeypatch, None)                           # a Hermes without the call: nobody can say, so none is
    assert not common.is_own_tool("mcp__emporia__whats_next")
    _hermes_plugins(monkeypatch, lambda: {"emporia-"})           # a plugin's own server with the prefix: a collision
    assert not common.is_own_tool("mcp__emporia__whats_next")

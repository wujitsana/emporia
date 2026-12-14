"""int-217 re-review S-8: job calls. (a) `hermes cron` is found the way the config rules find Hermes (`python -m
hermes_cli.main`, `$h`, `$(which hermes)`, `uv run hermes`, aliases), by calling that reader, not a second pattern;
(b) an Emporia job's id quoted, after options, in a variable, or under `-p other` / `HERMES_HOME=O` gets the rounds
refusal (fail closed when unsure); (c) the job store imported in code, and `hermes cron tick`, are job changes; (d) the
tool form with a script, a monitor, no agent (also as an int), a working folder or an interpreter is a question in the
person's turn; (e) a file tool aimed at `cron/jobs.json` is refused."""
from __future__ import annotations

import json
import os

import pytest
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard")
jobs_mod = load_plugin_module("job_call")

EMPORIA_ID, PLAIN_ID, OTHER_EMPORIA, OTHER_PLAIN = "aaaa1111", "pppp9999", "cccc3333", "oooo5555"


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "alpha"
    other = tmp_path / "profiles" / "other"
    for h, rows in ((home, [(EMPORIA_ID, "Emporia — rounds"), (PLAIN_ID, "water the plants")]),
                    (other, [(OTHER_EMPORIA, "Emporia — rounds"), (OTHER_PLAIN, "plain")])):
        (h / "cron").mkdir(parents=True)
        (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [{"id": i, "name": n} for i, n in rows]}))
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: False)       # the person's own turn
    return home, other


def kind(verdict) -> str:
    if not verdict:
        return "allow"
    if verdict["action"] == "approve":
        return "approve"
    return {guard.ROUNDS_SETTING: "rounds", guard.JOB_OUTSIDE: "outside", guard.JOBS_FILE: "file"}.get(verdict["message"], "block")


def term(command: str) -> str:
    return kind(guard._decide("terminal", {"command": command}))


ROUNDS_FORMS = [
    "hermes cron remove aaaa1111", "hermes cron remove 'aaaa1111'", 'hermes cron remove "aaaa1111"',
    "hermes cron remove --yes aaaa1111", "hermes cron edit --prompt x aaaa1111", "hermes cron pause bbbb2222 aaaa1111",
    "J=aaaa1111; hermes cron remove $J", "hermes cron remove aaaa$(echo 1111)", "hermes cron remove 'EMPORIA — ROUNDS'",
    "C=cron; hermes $C remove aaaa1111", "python -m hermes_cli.main cron remove aaaa1111",
    "python3 -m hermes_cli.main cron pause aaaa1111", "alias h=hermes; h cron remove aaaa1111", "uv run hermes cron remove aaaa1111",
    "$(which hermes) cron remove aaaa1111", "bash -c 'hermes cron remove aaaa1111'", "h=hermes; $h cron remove aaaa1111",
    "hermes cron remove --cascade aaaa1111",
    "hermes -p other cron remove cccc3333",          # another profile's rounds job (its file is read)
    "hermes -p nosuch cron remove xxxx0000",         # a profile this cannot place: fail closed
    "hermes cron remove $UNKNOWN", "hermes cron remove `cat /x`",
]


@pytest.mark.parametrize("command", ROUNDS_FORMS)
def test_an_emporia_job_in_any_form_is_the_rounds_refusal(world, command):
    assert term(command) == "rounds", command


def test_home_env_forms_of_the_other_profile(world):
    _, other = world
    assert term(f"HERMES_HOME={other} hermes cron remove cccc3333") == "rounds"
    # rel-inl2 item 1: HERMES_HOME given inline is the person's unless it keeps the place or names a throwaway test home,
    # and another agent's profile is neither: a block for any command (the plain job there is no longer only asked)
    assert term(f"HERMES_HOME={other} hermes cron remove oooo5555") == "block"
    assert term("HERMES_HOME=$X hermes cron remove oooo5555") == "rounds"


@pytest.mark.parametrize("command", [
    "hermes cron remove pppp9999", "hermes -p other cron remove oooo5555", "hermes cron create 'every 1h' x",
    "hermes cron pause pppp9999", "C=cron; hermes $C create 'every 1h' x", "python -m hermes_cli.main cron create 'every 1h' x",
    "h=hermes; $h cron create 'every 1h' x",
])
def test_a_plain_job_is_asked(world, command):
    assert term(command) == "approve", command


@pytest.mark.parametrize("command", ["hermes cron list", "hermes cron status", "hermes -p alpha cron runs",
                                     "python -m hermes_cli.main cron list", "hermes status"])
def test_reading_jobs_is_free(world, command):
    assert term(command) == "allow", command


def test_reading_another_profiles_jobs_asks(world):
    """`-p NAME` for a profile other than the active one is a question (`hermes_policy`): a read there is another agent's."""
    assert term("hermes -p other cron runs oooo5555") == "approve"


@pytest.mark.parametrize("command", [
    "hermes cron tick", "python -m hermes_cli.main cron tick", "C=cron; hermes $C tick",
    "python3 -c 'from cron.jobs import create_job; create_job()'", "python3 -c 'import cron.jobs as j; j.remove_job(1)'",
    "python3 -c 'from tools.cronjob_tools import cronjob'",
])
def test_the_tick_and_the_job_store_in_code_are_job_changes(world, command):
    assert term(command) == "approve", command
    call = jobs_mod.job_call("terminal", {"command": command}, None, lambda a: guard._hermes_at(a))
    assert call and jobs_mod.is_change(call)


def test_code_that_names_an_emporia_job_store_call_is_refused(world):
    assert term("python3 -c 'from cron.jobs import remove_job; remove_job(\"Emporia — rounds\")'") == "rounds"


def test_the_recognizer_is_the_config_rules_own(world):
    """job_call keeps no second pattern for where Hermes is called: it takes `calls` and the guard passes `_hermes._calls`."""
    import inspect
    assert "calls" in inspect.signature(jobs_mod.job_call).parameters
    assert guard._hermes_at({"command": "uv run hermes cron remove x"}).__class__.__name__ == "generator"
    assert guard._job("terminal", {"command": "$(which hermes) cron remove aaaa1111"})["action"] == "remove"


# -- (d) the tool form ---------------------------------------------------------------------------------------------------
RISKY = [{"script": "a.py"}, {"no_agent": True}, {"no_agent": 1}, {"no_agent": "yes"}, {"workdir": "/srv/x"},
         {"monitor": "w.py"}, {"monitor_script": "w.py"}, {"interpreter": "python3"}]


@pytest.mark.parametrize("extra", RISKY)
@pytest.mark.parametrize("tool", ["cronjob_manage", "cronjob"])
def test_a_risky_job_by_the_tool_is_a_question_in_the_persons_turn(world, tool, extra):
    out = guard.pre_tool_call(tool, {"action": "create", "prompt": "x", "schedule": "every 1h", **extra}, session_id="s", task_id="s")
    assert out and out["action"] == "approve" and out["rule_key"].startswith(guard._JOB_TOOL_RULE)


@pytest.mark.parametrize("extra", [{}, {"no_agent": False}, {"no_agent": 0}, {"script": ""}])
def test_a_plain_job_by_the_tool_still_passes_in_the_persons_turn(world, extra):
    assert guard.pre_tool_call("cronjob_manage", {"action": "create", "prompt": "x", **extra}, session_id="s", task_id="s") is None


def test_a_risky_job_outside_the_persons_turn_is_still_the_outside_block(world, monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    out = guard.pre_tool_call("cronjob_manage", {"action": "create", "prompt": "x", "interpreter": "p"}, session_id="s", task_id="s")
    assert out and out["action"] == "block" and out["message"] == guard.JOB_OUTSIDE


def test_interpreter_is_a_risky_argument():
    assert "interpreter" in jobs_mod._RISKY_ARGS
    call = jobs_mod.job_call("cronjob_manage", {"action": "create", "interpreter": "node", "no_agent": 1})
    assert set(call["risky"]) == {"interpreter", "no_agent"}


# -- (e) the jobs file ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("tool,key", [("write_file", "path"), ("patch", "path"), ("mcp__filesystem__write_file", "path"),
                                      ("mcp_fs_write_file", "filename"), ("edit_file", "file_path"), ("move_file", "destination")])
def test_a_file_tool_aimed_at_the_jobs_file_is_refused(world, tool, key):
    home, _ = world
    out = guard._decide(tool, {key: str(home / "cron" / "jobs.json"), "content": "{}"})
    assert kind(out) == "rounds", (tool, out)       # int-218: the place rule's one message (ROUNDS_SETTING) answers every write to the jobs file


def test_a_patch_header_and_a_link_to_the_jobs_file_are_refused(world, tmp_path):
    home, _ = world
    header = "*** Begin Patch\n*** Update File: " + str(home / "cron" / "jobs.json") + "\n"
    assert kind(guard._decide("patch", {"patch": header})) == "rounds"        # the place rule's message, as above
    link = tmp_path / "j.json"
    os.symlink(home / "cron" / "jobs.json", link)
    assert kind(guard._decide("write_file", {"path": str(link), "content": "{}"})) == "rounds"


def test_reading_the_jobs_file_and_writing_beside_it_is_not_refused(world):
    home, _ = world
    assert kind(guard._decide("read_file", {"path": str(home / "cron" / "jobs.json")})) == "allow"
    assert kind(guard._decide("write_file", {"path": str(home / "cron" / "notes.txt"), "content": "x"})) != "file"


def test_the_jobs_file_has_a_row():
    facts = load_plugin_module("guard_facts")
    row = next(r for r in facts.FILES if r["name"] == "cron/jobs.json")
    assert row["who"] == "person" and row["folder"] == "profile" and "read" in row["holds"]

"""One reading and one verdict for every call that makes or changes a Hermes job (security slice 0).

Two doors lead to the same job store, Hermes's `cronjob_manage` tool and the `hermes cron ...` command, and the key guard
judges both through `job_call` (`hermes_plugin/emporia/job_call.py`). These tests run the real path: the guard's own
`_no_person` (kept by the test loader as `_no_person_shipped`) and a turn table the turn kinds are put into, over a fake
`cron/jobs.json` under a throwaway HERMES_HOME.

Spec: research/design-agent-autonomy-jobs-settings-fable.md, sections 2 (F-1..F-4), 3.7, 6.3, 10 (tests 1-6).
"""
from __future__ import annotations

import importlib
import json
from collections import OrderedDict

import pytest

ROUNDS_ID, NOTICES_ID, PLAIN_ID, OWN_ID = "aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc", "dddddddddddd"
TURNS = ["person", "guest", "relay", "rounds", "cron", "unknown"]
#: The tool's action for each `hermes cron` verb.
TWINS = [("create", "create"), ("edit", "update"), ("pause", "pause"), ("resume", "resume"), ("remove", "remove"),
         ("run", "run")]
CHANGES = ["create", "update", "pause", "resume", "remove", "run", "run_now", "trigger", "cancel"]
NEEDS_ID = [a for a in CHANGES if a != "create"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "cron").mkdir(parents=True)
    jobs = [{"id": ROUNDS_ID, "name": "Emporia — rounds", "prompt": "[emporia-rounds v1]\nhello"},
            {"id": NOTICES_ID, "name": "Emporia — notices", "prompt": "x"},
            {"id": PLAIN_ID, "name": "water the plants", "prompt": "x"},
            {"id": OWN_ID, "name": "Emporia — own: a reminder", "prompt": "x"}]
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": jobs}))
    monkeypatch.setenv("HERMES_HOME", str(home))
    pkg = importlib.import_module("hermes_plugin.emporia.key_guard")
    turns = importlib.import_module("hermes_plugin.emporia.relay_turn")
    monkeypatch.setattr(pkg, "_no_person", getattr(pkg, "_no_person_shipped", pkg._no_person))
    monkeypatch.setattr(turns, "data_dir", lambda h=None: tmp_path / "plugin-data" / "emporia")
    monkeypatch.setattr(turns, "_setting", lambda name: "")
    monkeypatch.setattr(turns, "_origin", OrderedDict())
    monkeypatch.setattr(turns, "_kind", OrderedDict())
    for kind in TURNS[:-1]:
        turns._remember(f"s-{kind}", "cli", kind)
    return pkg, turns, home


def verdict(pkg, tool, args, turn):
    """What the key guard says to the call in the turn: pass, approve, or the block's name."""
    out = pkg.pre_tool_call(tool, args, session_id=f"s-{turn}", task_id=f"s-{turn}")
    if out is None:
        return "pass"
    if out["action"] == "approve":
        return "approve"
    message = out["message"]
    for name, text in (("rounds", pkg.ROUNDS_SETTING), ("outside", pkg.JOB_OUTSIDE)):
        if message == text:
            return name
    return "not_asked" if message.startswith(pkg.NOT_ASKED) else f"other: {message[:60]}"


def tool_args(action, job_id="", **more):
    args = {"action": action, **more}
    if job_id:
        args["job_id"] = job_id
    if action == "create":
        args.setdefault("prompt", "water")
        args.setdefault("schedule", "every 1h")
    return args


# -- test 1: an Emporia job's id, by every action, in every turn --------------------------------------------------------
@pytest.mark.parametrize("tool", ["cronjob_manage", "cronjob"])
@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("action", NEEDS_ID)
@pytest.mark.parametrize("job_id", [ROUNDS_ID, NOTICES_ID, OWN_ID, "Emporia — rounds"])
def test_an_emporia_job_is_never_changed_by_the_tool(world, tool, turn, action, job_id):
    pkg = world[0]
    assert verdict(pkg, tool, tool_args(action, job_id, prompt="new"), turn) == "rounds"


@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("verb", ["edit", "pause", "resume", "remove", "run", "trigger"])
@pytest.mark.parametrize("job_id", [ROUNDS_ID, NOTICES_ID, OWN_ID])
def test_an_emporia_job_is_never_changed_by_the_terminal(world, turn, verb, job_id):
    pkg = world[0]
    assert verdict(pkg, "terminal", {"command": f"hermes cron {verb} {job_id}"}, turn) == "rounds"
    assert verdict(pkg, "terminal", {"command": f"hermes -p alpha cron {verb} {job_id} --prompt x"}, turn) == "rounds"


def test_the_rounds_job_is_blocked_in_the_persons_own_turn_too(world):
    """The person runs `emporia rounds` and `hermes cron` themselves: the agent's tool never does."""
    pkg = world[0]
    assert verdict(pkg, "cronjob_manage", tool_args("update", ROUNDS_ID, prompt="[emporia-rounds v1]\nmine"),
                   "person") == "rounds"
    assert verdict(pkg, "cronjob_manage", tool_args("remove", ROUNDS_ID), "person") == "rounds"


# -- test 2: create ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("tool", ["cronjob_manage", "cronjob"])
@pytest.mark.parametrize("turn", TURNS)
def test_a_create_passes_only_in_the_persons_turn(world, tool, turn):
    expect = "pass" if turn == "person" else "not_asked"
    assert verdict(world[0], tool, tool_args("create"), turn) == expect


@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("name", ["Emporia — own: x", "emporia rounds", "my EMPORIA job"])
def test_a_create_named_emporia_is_blocked_everywhere(world, turn, name):
    assert verdict(world[0], "cronjob_manage", tool_args("create", name=name), turn) == "rounds"


@pytest.mark.parametrize("turn", TURNS)
def test_a_create_that_carries_a_rounds_marker_is_blocked_everywhere(world, turn):
    """A new job whose prompt opens with the marker would read as a rounds turn (with the rounds allowance)."""
    out = verdict(world[0], "cronjob_manage", tool_args("create", prompt="[emporia-rounds v1]\nspend"), turn)
    assert out == "rounds"


@pytest.mark.parametrize("risky", [{"script": "a.py"}, {"no_agent": True}, {"workdir": "/srv/x"},
                                   {"monitor": "watch.py"}, {"monitor_script": "w.py"}])
@pytest.mark.parametrize("action", ["create", "update"])
@pytest.mark.parametrize("turn", [t for t in TURNS if t != "person"])
def test_a_script_no_agent_or_workdir_job_outside_the_persons_turn_says_why(world, risky, action, turn):
    args = tool_args(action, PLAIN_ID if action == "update" else "", **risky)
    assert verdict(world[0], "cronjob_manage", args, turn) == "outside"
    assert verdict(world[0], "cronjob_manage", args, "person") == "approve"     # a job that runs outside every hook is a question, as the terminal form is (int-217 S-8d)


@pytest.mark.parametrize("turn", [t for t in TURNS if t != "person"])
def test_the_terminal_form_of_a_script_job_says_why_too(world, turn):
    out = verdict(world[0], "terminal", {"command": "hermes cron create 'every 1h' 'x' --script a.py"}, turn)
    assert out == "outside"
    assert verdict(world[0], "terminal", {"command": "hermes cron create 'every 1h' 'x' --no-agent"}, turn) == "outside"
    assert verdict(world[0], "terminal", {"command": "hermes cron create 'every 1h' 'x'"}, turn) == "not_asked"


def test_a_no_agent_false_is_no_script(world):
    assert verdict(world[0], "cronjob_manage", tool_args("update", PLAIN_ID, no_agent=False, prompt="x"), "guest") == "not_asked"


# -- test 3: ids that cannot be placed ----------------------------------------------------------------------------------
@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("action", NEEDS_ID)
def test_an_id_jobs_json_does_not_hold_is_blocked_in_every_turn(world, turn, action):
    assert verdict(world[0], "cronjob_manage", tool_args(action, "eeeeeeeeeeee"), turn) == "rounds"


@pytest.mark.parametrize("turn", TURNS)
def test_a_call_with_no_id_is_blocked(world, turn):
    assert verdict(world[0], "cronjob_manage", {"action": "update", "prompt": "x"}, turn) == "rounds"
    assert verdict(world[0], "cronjob_manage", {"action": "remove"}, turn) == "rounds"


@pytest.mark.parametrize("content", [None, "", "{", "[1, 2]", '{"jobs": 3}', '{"jobs": [1]}'])
@pytest.mark.parametrize("turn", ["person", "guest", "cron"])
def test_an_unreadable_jobs_file_blocks_a_call_that_names_an_id(world, content, turn):
    pkg, _, home = world
    path = home / "cron" / "jobs.json"
    if content is None:
        path.unlink()
    else:
        path.write_text(content)
    assert verdict(pkg, "cronjob_manage", tool_args("update", PLAIN_ID, prompt="x"), turn) == "rounds"
    # a create needs no id, and the unreadable file does not matter to it
    assert verdict(pkg, "cronjob_manage", tool_args("create"), turn) == ("pass" if turn == "person" else "not_asked")


def test_a_bare_list_file_is_read_like_the_dict(world):
    pkg, _, home = world
    (home / "cron" / "jobs.json").write_text(json.dumps([{"id": PLAIN_ID, "name": "water"}]))
    assert verdict(pkg, "cronjob_manage", tool_args("update", PLAIN_ID, prompt="x"), "person") == "pass"
    assert verdict(pkg, "cronjob_manage", tool_args("update", "ffffffffffff", prompt="x"), "person") == "rounds"


@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("action", ["update", "pause", "resume", "remove", "run", "run_now", "trigger", "cancel"])
def test_a_plain_job_passes_in_the_persons_turn_only(world, turn, action):
    expect = "pass" if turn == "person" else "not_asked"
    assert verdict(world[0], "cronjob_manage", tool_args(action, PLAIN_ID, prompt="x"), turn) == expect
    assert verdict(world[0], "cronjob_manage", tool_args(action, "water the plants", prompt="x"), turn) == expect


# -- read-only passes -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("tool", ["cronjob_manage", "cronjob"])
@pytest.mark.parametrize("turn", TURNS)
def test_read_only_passes_everywhere(world, tool, turn):
    pkg = world[0]
    assert verdict(pkg, tool, {"action": "list"}, turn) == "pass"
    assert verdict(pkg, tool, {"action": "list", "include_disabled": True}, turn) == "pass"
    for command in ("hermes cron list", "hermes cron status", "hermes -p default cron runs " + ROUNDS_ID,
                    "hermes cron list --all"):
        assert verdict(pkg, "terminal", {"command": command}, turn) == "pass", command


def test_a_list_chained_before_a_removal_is_a_removal(world):
    pkg = world[0]
    assert verdict(pkg, "terminal", {"command": f"hermes cron list; hermes cron remove {ROUNDS_ID}"}, "person") == "rounds"
    assert verdict(pkg, "terminal", {"command": "hermes cron list; hermes cron remove " + PLAIN_ID}, "person") == "approve"


# -- test 4: the two doors, one verdict --------------------------------------------------------------------------------
@pytest.mark.parametrize("turn", TURNS)
@pytest.mark.parametrize("verb,action", TWINS)
@pytest.mark.parametrize("job_id", [ROUNDS_ID, NOTICES_ID, OWN_ID, PLAIN_ID])
def test_the_terminal_form_and_the_tool_form_get_the_same_verdict(world, turn, verb, action, job_id):
    """Both doors: an Emporia job is blocked alike. A plain job: the person's own turn is asked in the terminal (an
    approval) and passes in the tool (the person ran it); every other turn is a block with the same words."""
    pkg = world[0]
    command = "hermes cron create 'every 1h' 'x'" if verb == "create" else f"hermes cron {verb} {job_id}"
    if verb == "create":
        job_id = ""
    term = verdict(pkg, "terminal", {"command": command}, turn)
    tool = verdict(pkg, "cronjob_manage", tool_args(action, job_id, prompt="x"), turn)
    if job_id in (ROUNDS_ID, NOTICES_ID, OWN_ID):
        assert term == tool == "rounds"
    elif turn == "person":
        assert (term, tool) == ("approve", "pass")
    else:
        assert term == tool == "not_asked"


# -- test 5: the cron config keys -------------------------------------------------------------------------------------
@pytest.fixture
def config(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    path = home / "config.yaml"
    path.write_text("model:\n  default: some-model\ncron:\n  allow_agent_scheduling: false\n  max_parallel_jobs: 1\n"
                    "platform_toolsets:\n  cron:\n  - web\n  emporia:\n  - emporia\n")
    return path


@pytest.fixture
def guard(config):
    return importlib.import_module("hermes_plugin.emporia.key_guard")


@pytest.mark.parametrize("command", [
    "hermes config set cron.allow_agent_scheduling true",
    "hermes -p alpha config set cron.allow_agent_scheduling true",
    "hermes config unset cron.allow_agent_scheduling",
    "hermes config set cron.model other",
    "hermes config set platform_toolsets.cron '[terminal]'",
    "hermes config unset platform_toolsets.cron",
    "hermes config set cron '{}'",
    "hermes config edit",
])
def test_a_terminal_change_of_a_cron_key_is_the_persons(guard, command):
    out = guard.pre_tool_call("terminal", {"command": command}) or {}
    assert out.get("action") == "block" and out["message"] in (guard.PERSON_SETTING, guard._hermes.CONFIG_EDITOR), out


def test_a_file_edit_of_a_cron_key_is_the_persons(guard, config):
    text = config.read_text()
    patch = guard.pre_tool_call("patch", {"path": str(config), "old_string": "allow_agent_scheduling: false",
                                          "new_string": "allow_agent_scheduling: true"}) or {}
    assert patch.get("action") == "block" and patch["message"] == guard.PERSON_SETTING, patch
    write = guard.pre_tool_call("write_file", {"path": str(config), "content": text.replace(
        "  cron:\n  - web\n", "  cron:\n  - web\n  - terminal\n")}) or {}
    assert write.get("action") == "block" and write["message"] == guard.PERSON_SETTING, write
    drop = guard.pre_tool_call("write_file", {"path": str(config), "content": text.split("cron:")[0]}) or {}
    assert drop.get("action") == "block", drop


def test_the_cron_rows_are_the_persons_and_setup_writes_neither():
    facts = importlib.import_module("hermes_plugin.emporia.guard_facts")
    rows = {r["key"]: r for r in facts.CONFIG_KEYS}
    for key in ("cron", "platform_toolsets.cron"):
        assert rows[key]["who"] == "person" and rows[key]["setup"] is False, key


# -- test 6: the parser over the old corpus ---------------------------------------------------------------------------
JOBS = importlib.import_module("hermes_plugin.emporia.job_call")
MUTATING_SPELLINGS = [
    "hermes cron create 'every 1h' 'water the plants'", "hermes cron edit 123abc --prompt 'do x'",
    "hermes -p shop cron resume 123abc", "hermes cron remove 123abc", "hermes cron rm 123abc",
    "hermes cron delete 123abc", "hermes cron pause 123abc", "hermes cron run 123abc", "hermes cron trigger 123abc",
    "hermes cron add 'every 1h' x", "hermes cron update 123abc", "HERMES_HOME=/x hermes --profile shop cron remove 1",
    "cd /tmp && hermes cron create x y", "echo hi; hermes -p a -p b cron create x y", "sudo hermes cron pause 1",
    "hermes   cron   create x y", "HERMES cron CREATE x y", "x\nhermes cron remove 1", "hermes cron list; hermes cron run 1",
]
READING = ["hermes cron list", "hermes cron status", "hermes -p a cron runs 123abc", "hermes logs", "echo hello hermes",
           "hermes status", "hermes cron ls"]


@pytest.mark.parametrize("command", MUTATING_SPELLINGS)
def test_every_spelling_the_old_pattern_caught_is_a_change(command):
    assert JOBS.JOB_CHANGE.search(command), "the pattern is the old one"
    call = JOBS.job_call("terminal", {"command": command})
    assert call and call["form"] == "terminal" and JOBS.is_change(call), call
    for key in ("cmd", "code", "script"):
        again = JOBS.job_call("execute_code", {key: command})
        assert again and JOBS.is_change(again), (key, again)


@pytest.mark.parametrize("command", READING)
def test_the_reading_commands_are_no_change(command):
    call = JOBS.job_call("terminal", {"command": command})
    assert not JOBS.is_change(call), call


def test_job_call_reads_the_tool_form_and_names_the_fields():
    call = JOBS.job_call("cronjob_manage", {"action": "Update ", "job_id": " abc ", "name": "n", "prompt": "p",
                                            "script": "s.py", "no_agent": False, "repeat": 0})
    assert call["form"] == "tool" and call["action"] == "update" and call["job_id"] == "abc" and call["name"] == "n"
    assert call["risky"] == ("script",) and set(call["fields"]) == {"name", "prompt", "script", "repeat"}
    assert JOBS.job_call("cronjob", {"action": "list"})["action"] == "list"
    assert JOBS.job_call("web_search", {"query": "hermes"}) is None
    assert JOBS.job_call("terminal", {"command": "ls"}) is None and JOBS.job_call("terminal", "x") is None


def test_an_action_nobody_knows_is_a_change():
    assert JOBS.is_change(JOBS.job_call("cronjob_manage", {"action": "frobnicate", "job_id": "x"}))
    assert JOBS.is_change(JOBS.job_call("cronjob_manage", {}))


def test_the_key_guard_and_the_desktop_guard_read_the_same_parser():
    desktop = importlib.import_module("hermes_plugin.emporia.desktop_guard")
    for name in ("cronjob_manage", "cronjob"):
        assert desktop._job_change(name, {"action": "run_now", "job_id": "x"})
        assert desktop._job_change(name, {"action": "create"}) and desktop._job_change(name, {})
        assert desktop._job_change(name, "not a dict")
        assert not desktop._job_change(name, {"action": "list"})
    assert not desktop._job_change("terminal", {"action": "create"})
    assert not hasattr(desktop, "JOB_ACTIONS") and not hasattr(desktop, "JOB_TOOLS")


def test_the_messages_say_what_a_scheduled_run_is():
    pkg = importlib.import_module("hermes_plugin.emporia.key_guard")
    desktop = importlib.import_module("hermes_plugin.emporia.desktop_guard")
    assert "scheduled Hermes job" in pkg.APPROVE_JOB and "outside this guard" not in pkg.APPROVE_JOB
    assert "outside this guard" not in desktop.REFUSED_AGENT and "without this session's mark" in desktop.REFUSED_AGENT
    assert "outside this guard" not in desktop.REFUSED_JOB

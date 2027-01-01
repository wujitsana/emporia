"""Own jobs (autonomy slice 6): the plugin knows an own job's turn (`own`), holds it to Emporia's tools, and keeps it to the
person's daily turn budget and the pause."""
import json
import time
from types import SimpleNamespace

import pytest

from emporia import agent_settings, autonomy, autonomy_origins as origins, lessons, own_jobs
from tests.helpers.plugin import load_plugin_module

JOB = "ab12cd34ef56"
NOTE = "Look at the lab thread about spillway and say what changed."
SESSION = f"cron_{JOB}_20261214_090000"


@pytest.fixture
def kinds():
    return load_plugin_module("turn_kinds")


@pytest.fixture
def rt(tmp_path, monkeypatch):
    mod = load_plugin_module("relay_turn")
    monkeypatch.setattr(mod, "data_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(mod, "_setting", lambda name: "")
    monkeypatch.setattr(mod, "cron_fact", lambda: mod.turn_kinds.NO_FACT)
    return mod


def ledger(folder, *hermes_ids):
    rows = [{"id": f"j{i}", "label": f"job-{i}", "note": NOTE, "carrier": "timed", "hermes_id": h, "every_s": 3600}
            for i, h in enumerate(hermes_ids)]
    (folder / "own-jobs.json").write_text(json.dumps({"jobs": rows, "adds": []}))


# ── test 7: classify ─────────────────────────────────────────────────────────────────────────────────────────

def run(job):
    return SimpleNamespace(job_id=job, job_name="x", execution_id="e")


def test_a_run_of_an_own_job_is_an_own_turn_by_the_schedulers_word(kinds, tmp_path):
    ledger(tmp_path, JOB)
    assert kinds.classify("cron", "cron_any_20261214_090000", "do the job", "", tmp_path, cron=run(JOB)) == \
        ("rounds", "own", f"own:{JOB}")


def test_also_when_its_prompt_spells_the_rounds_marker_and_when_the_person_marked_the_id(kinds, tmp_path):
    ledger(tmp_path, JOB)
    (tmp_path / "person-jobs.json").write_text(json.dumps([JOB]))
    for prompt in (kinds.ROUNDS_MARKER + " look around", "[emporia-rounds v1]\nthe note", "hello"):
        assert kinds.classify("cron", SESSION, prompt, "", tmp_path, cron=run(JOB))[:2] == ("rounds", "own"), prompt


def test_without_the_schedulers_word_the_session_id_names_the_job(kinds, tmp_path):
    ledger(tmp_path, JOB)
    assert kinds.classify("cron", SESSION, "go", "", tmp_path, cron=kinds.NO_FACT)[:2] == ("rounds", "own")
    assert kinds.classify("cron", "cron_zzzzzzzzzzzz_20261214_090000", "go", "", tmp_path, cron=kinds.NO_FACT)[:2] == ("rounds", "cron")


def test_no_scheduled_run_is_never_an_own_job_whatever_it_says(kinds, tmp_path):
    ledger(tmp_path, JOB)
    # Hermes says it is no scheduled run: a session id of a cron look is a child of a job, not the job
    assert kinds.classify("cli", "s1", "hi", "", tmp_path, cron=None)[:2] == ("person", "")
    assert kinds.classify("telegram", SESSION, "hi", "eve", tmp_path, cron=None)[0] == "guest"
    assert kinds.classify("emporia", SESSION, "hi", "eve", tmp_path, cron=None)[0] == "relay"


def test_a_job_that_is_a_reminder_or_unlisted_is_not_an_own_job(kinds, tmp_path):
    (tmp_path / "own-jobs.json").write_text(json.dumps({"jobs": [{"id": "j1", "carrier": "round", "hermes_id": ""}]}))
    assert kinds.own_jobs(tmp_path) == set()
    assert kinds.classify("cron", SESSION, "go", "", tmp_path, cron=run(JOB))[:2] == ("rounds", "cron")
    (tmp_path / "own-jobs.json").write_text("not json")
    assert kinds.own_jobs(tmp_path) == set()


# ── test 8: what an own job's turn may do ────────────────────────────────────────────────────────────────

def begin(rt, tmp_path, sid=SESSION):
    ledger(tmp_path, JOB)
    rt.pre_llm_call(platform="cron", session_id=sid, task_id=sid, user_message="go", sender_id="")


def test_the_hook_notes_the_turn_as_own_in_the_table_and_for_the_runtime(rt, tmp_path):
    begin(rt, tmp_path)
    entry = json.loads((tmp_path / "autonomy.json").read_text())["turns"][SESSION]
    assert entry["origin"] == "rounds" and entry["kind"] == "own" and entry["sender"] == f"own:{JOB}"
    assert rt.autonomous_kind(SESSION, SESSION) == "rounds" and rt.is_own(SESSION, SESSION)
    assert not rt.person_turn(SESSION, SESSION)


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "ls"}), ("write_file", {"path": "/p/x", "content": "y"}), ("execute_code", {"code": "1"}),
    ("cronjob_manage", {"action": "create", "prompt": "x", "schedule": "every 1h"}), ("browser_navigate", {"url": "https://x"}),
    ("memory", {"action": "add", "content": "x"}), ("delegate_task", {"goal": "x"}),
])
def test_every_tool_that_is_not_emporias_is_refused_as_in_rounds(rt, tmp_path, tool, args):
    begin(rt, tmp_path)
    out = rt.pre_tool_call(tool_name=tool, args=args, session_id=SESSION, task_id=SESSION)
    assert out and out["action"] == "block"


def test_emporias_own_tools_pass_the_hook(rt, tmp_path):
    begin(rt, tmp_path)
    for name in ("mcp__emporia__whats_next", "mcp__emporia__my_jobs", "mcp__emporia__post"):
        assert rt.pre_tool_call(tool_name=name, args={}, session_id=SESSION, task_id=SESSION) is None, name


def test_an_own_turn_has_the_cron_refusals_and_the_rounds_limits_inside_emporias_tools(tmp_path):
    t = autonomy.Turn(True, "rounds", f"own:{JOB}", "k", "own")
    for tool in ("bless", "witness", "intend", "make_pledge", "register_x402_wallet", "confirm_delivery"):
        assert origins.refusal(t, tool, {}), tool
    assert origins.refusal(t, "post", {}) == "", "talk is allowed inside the rounds budget"
    assert origins.write_limit(t) == origins.MAX_WRITES_PER_TURN
    assert not origins.stranger_started(t) and origins.turn_class(t) == "own"
    assert lessons.refusal(t), "a job's own turn keeps no lessons"
    assert own_jobs.refusal(t), "and makes no job"


def test_a_child_of_an_own_turn_stays_an_own_turn(rt, tmp_path):
    begin(rt, tmp_path)
    rt.inherit(SESSION, "child1")
    assert rt.is_own("child1", "") and rt.autonomous_kind("child1", "") == "rounds"
    rt.pre_llm_call(platform="subagent", session_id="child1", parent_session_id=SESSION, user_message="sub task")
    entry = json.loads((tmp_path / "autonomy.json").read_text())["turns"]["child1"]
    assert entry["origin"] == "rounds" and entry["kind"] == "own", "the runtime's entry carries the parent's narrow kind"
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id="child1", task_id="") ["action"] == "block"


def test_a_child_of_an_unknown_parent_is_blocked(rt, tmp_path):
    rt.inherit("never-seen", "child2")
    assert not rt.is_own("child2", "")
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id="child2", task_id="")


def test_an_unknown_childs_tools_are_emporias_only_and_its_own_turn_registers_it_too(rt, monkeypatch):
    monkeypatch.setattr(rt, "is_own_tool", lambda name: name.startswith("mcp__emporia__"))
    rt.inherit("never-seen", "c3")
    assert rt.pre_tool_call(tool_name="mcp__emporia__whats_next", args={}, session_id="c3", task_id="") is None
    rt.pre_llm_call(platform="subagent", session_id="c4", parent_session_id="", user_message="sub task")      # no parent id at all
    assert rt.pre_tool_call(tool_name="write_file", args={"path": "x"}, session_id="c4", task_id="")["action"] == "block"
    rt.pre_llm_call(platform="subagent", session_id="c5", parent_session_id="evicted", user_message="sub task")
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id="c5", task_id="t5")["action"] == "block"


def test_every_rule_reads_an_unknown_child_as_nobodys_turn_payments_included(rt, monkeypatch):
    from hermes_plugin.emporia import money_guard
    monkeypatch.setattr(money_guard, "relay_turn", rt)
    monkeypatch.setattr(money_guard, "mainnet_on", lambda: True)
    monkeypatch.setattr(money_guard, "runtime_is_stale", lambda: False)
    tool = money_guard.TOOL_PREFIX + sorted(money_guard.MONEY_TOOLS - {"bless"})[0]
    rt.inherit("never-seen", "kid")
    assert rt.autonomous_kind("kid") == "relay"
    assert money_guard.pre_tool_call(tool, session_id="kid", args={})["action"] == "block"
    assert rt.autonomous_kind("a_persons_own") == ""
    assert money_guard.pre_tool_call(tool, session_id="a_persons_own", args={}) is None


def test_the_unknown_child_rule_is_never_a_top_level_sessions_and_ends_with_the_child(rt):
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id="never-begun", task_id="") is None
    rt.inherit("never-seen", "c6")
    rt.forget("c6")
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id="c6", task_id="") is None
    rt.inherit("never-seen", "c7")
    rt.pre_llm_call(platform="cli", session_id="c7", user_message="hello", sender_id="")        # the id begins a top-level turn
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id="c7", task_id="") is None


def test_the_unknown_children_are_a_bounded_set(rt):
    for i in range(rt._MAX + 50):
        rt.inherit("never-seen", f"kid{i}")
    assert len(rt._unknown_children) <= rt._MAX
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id=f"kid{rt._MAX + 49}", task_id="")


# ── test 12: the budget and the pause ────────────────────────────────────────────────────────────────────

@pytest.fixture
def cap(tmp_path, monkeypatch):
    mod = load_plugin_module("turn_cap")
    settings = {}
    monkeypatch.setattr(mod, "_home", lambda: tmp_path)
    monkeypatch.setattr(mod, "_setting", lambda name: settings.get(name, ""))
    monkeypatch.setattr(mod, "_is_own", lambda session_id, task_id: session_id.startswith("cron_own"))
    mod.data_dir(tmp_path).mkdir(parents=True)
    mod.settings = settings
    return mod


def fire(cap, n=1):
    return [cap.pre_llm_call(platform="cron", session_id="cron_own1_x", task_id="t") for _ in range(n)]


def test_the_budget_defaults_to_four_a_day_and_the_next_fire_is_blocked_before_any_model_call(cap, tmp_path):
    assert cap.own_budget() == 4
    assert fire(cap, 4) == [None] * 4
    out = fire(cap)[0]
    assert out["action"] == "block" and "EMPORIA_OWN_JOB_TURNS" in out["message"]
    assert cap.own_used(tmp_path) == 4 and cap.own_waited(tmp_path) == 1, "a held turn is counted apart, not as used"


def test_a_budget_of_zero_blocks_the_first_fire(cap, tmp_path):
    cap.settings["EMPORIA_OWN_JOB_TURNS"] = "0"
    out = fire(cap)[0]
    assert out["action"] == "block" and "reminders" not in out["message"] and cap.own_used(tmp_path) == 0


def test_a_paused_profile_blocks_the_fire(cap, tmp_path):
    (cap.data_dir(tmp_path) / "pause.json").write_text("{}")
    out = fire(cap)[0]
    assert out["action"] == "block" and "paused" in out["message"]


def test_fires_older_than_a_day_fall_out_and_a_bad_setting_is_the_default(cap, tmp_path):
    old = time.time() - cap.WINDOW - 5
    (cap.data_dir(tmp_path) / cap.FILE).write_text(json.dumps({"turns": [], "own": [old] * 4}))
    assert fire(cap) == [None]
    cap.settings["EMPORIA_OWN_JOB_TURNS"] = "lots"
    assert cap.own_budget() == cap.OWN_DEFAULT


def test_other_turns_are_not_counted_and_the_relay_counter_keeps_the_own_list(cap, tmp_path):
    assert [cap.pre_llm_call(platform="cron", session_id="cron_other_x", task_id="t") for _ in range(9)] == [None] * 9
    assert cap.own_used(tmp_path) == 0
    fire(cap, 2)
    assert cap.pre_llm_call(platform="emporia") is None                           # a relay turn rewrites turns.json
    assert cap.own_used(tmp_path) == 2 and cap.used(tmp_path) == 1


def test_the_notice_says_how_many_turns_waited_and_names_no_note(cap, tmp_path, monkeypatch):
    notices = load_plugin_module("notices")
    cap.settings["EMPORIA_OWN_JOB_TURNS"] = "1"
    fire(cap, 3)
    ledger(cap.data_dir(tmp_path), JOB)
    monkeypatch.setattr(notices, "_turn_cap", lambda: cap)
    found = {n["id"]: n["text"] for n in notices.collect(tmp_path, probe=False)}
    assert "2 turns of the agent's own jobs waited today" in found["own_waited"] and "own_job_turns" in found["own_waited"]
    assert "1 turn of its own jobs in the last day, of 1 you allow" in found["own_jobs"] and NOTE not in " ".join(found.values())


# ── the setting ──────────────────────────────────────────────────────────────────────────────────────────

def test_the_setting_is_the_persons_with_a_default_of_four():
    row = agent_settings.BY_KEY["own_job_turns"]
    assert row.env == "EMPORIA_OWN_JOB_TURNS" and row.who == "person" and row.guard == "wake" and row.editable
    shown = {r["key"]: r for r in agent_settings.rows({})}["own_job_turns"]
    assert shown["default"] is True and shown["value"].startswith("4")
    assert {r["key"]: r for r in agent_settings.rows({"EMPORIA_OWN_JOB_TURNS": "0"})}["own_job_turns"]["value"] == "reminders only"


def test_a_counter_that_cannot_be_read_or_written_blocks_the_turn_it_never_runs_uncounted(cap, monkeypatch):
    # Red before: the OSError left the hook by exception and the turn then ran, uncounted.
    def broken(*a, **k):
        raise OSError("read-only file system")
    monkeypatch.setattr(cap, "make_folder", broken)
    out = fire(cap)[0]
    assert out["action"] == "block" and "counter" in out["message"]


# ── a child of an unknown parent: after a compaction, in the runtime's own table, and payments ───────────────

def test_an_unknown_child_stays_one_when_its_session_id_rotates(rt):
    rt.inherit("never-seen", "kid")
    rt.rekey("kid", "kid2")
    assert rt.autonomous_kind("kid2") == "relay" and rt.unknown_child("kid2")
    rt.rekey("a_persons_own", "a_persons_next")
    assert rt.autonomous_kind("a_persons_next") == ""


def _turns(tmp_path):
    return json.loads((tmp_path / "autonomy.json").read_text())["turns"]


def test_the_runtime_never_reads_an_unknown_child_as_the_person_whose_turn_is_live_beside_it(rt, tmp_path, monkeypatch):
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "untracked_person", lambda: False)
    rt.pre_llm_call(platform="cli", session_id="mine", task_id="mine", user_message="hello", sender_id="")
    assert autonomy.current().origin == "person"
    rt.pre_llm_call(platform="subagent", session_id="kid", parent_session_id="never-seen", user_message="sub task")
    assert _turns(tmp_path)["kid"]["origin"] == "relay" and autonomy.current().origin == "relay"
    rt.post_llm_call(session_id="kid", task_id="")
    assert autonomy.current().origin == "person", "the person's own turn has its limits back when the child ended"


def test_an_unknown_child_that_began_with_no_hook_gets_its_entry_at_its_first_tool_call(rt, tmp_path):
    rt.inherit("never-seen", "fork")
    rt.pre_tool_call(tool_name="mcp__emporia__whats_next", args={}, session_id="fork", task_id="")
    assert _turns(tmp_path)["fork"]["origin"] == "relay"
    rt.forget("fork")
    assert "fork" not in _turns(tmp_path)


def test_an_unknown_child_pays_on_no_network(rt, monkeypatch):
    from hermes_plugin.emporia import money_guard
    monkeypatch.setattr(money_guard, "relay_turn", rt)
    monkeypatch.setattr(money_guard, "mainnet_on", lambda: False)
    monkeypatch.setattr(money_guard, "runtime_is_stale", lambda: False)
    tool = money_guard.TOOL_PREFIX + sorted(money_guard.MONEY_TOOLS - {"bless"})[0]
    rt.inherit("never-seen", "kid")
    assert money_guard.pre_tool_call(tool, session_id="kid", args={})["message"] == money_guard.UNKNOWN_PARENT
    assert money_guard.pre_tool_call(tool, session_id="a_persons_own", args={}) is None


def test_an_unknown_child_stays_one_when_the_plugin_is_loaded_again(rt, tmp_path):
    """The module's memory is empty after a reload; the table still says whose turn it is not."""
    rt.pre_llm_call(platform="subagent", session_id="kid", parent_session_id="never-seen", user_message="sub task")
    rt.inherit("never-seen", "fork")
    rt.pre_tool_call(tool_name="mcp__emporia__whats_next", args={}, session_id="fork", task_id="")
    for memory in (rt._unknown_children, rt._kind, rt._children, rt._looked):
        memory.clear()
    for sid in ("kid", "fork"):
        assert rt.autonomous_kind(sid) == "relay" and rt.unknown_child(sid), sid

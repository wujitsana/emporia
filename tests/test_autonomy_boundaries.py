"""The autonomy boundaries, pinned in one table: every kind of turn against every action an agent might take for itself.

The expected verdicts below are written from the design (`research/design-agent-autonomy-jobs-settings-fable.md`, 3.1, 3.3, 3.7,
4.1, D1-D5) and the int-219 review ("What fails closed", "Known limits"), not read off the code. A row where the code
disagrees is marked `xfail(strict=True)` in `DISAGREES` with the reason; it turns red the day the code is fixed, so the
mark has to go with the fix.

The turns are real: each is begun through the plugin's own `pre_llm_call` (`relay_turn`), which classifies it, fills the
plugin's turn table and writes the entry the runtime reads (`autonomy.json`); a delegated child is begun the same way with
its parent's session id. The verdict of a call is the first refusal of the layers that run it: the plugin's hooks
(`relay_turn.pre_tool_call`, then `key_guard.pre_tool_call`, as shipped) and the runtime (`own_jobs`, `self_settings`,
`autonomy.guard`, `autonomy.gate_spend`, `agent_wallet.require_approval`). Three verdicts: `pass` (it goes ahead), `ask`
(the operator is asked), `block`.
"""
from __future__ import annotations

import importlib
import json
import types

import pytest

from emporia import agent_wallet, autonomy, hermes_cron, own_jobs, self_settings, settings_registry as reg

P = "mcp__emporia__"
MARKER = "[emporia-rounds v1]"
ROUNDS_ALLOWANCE = "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"
RELAY_ALLOWANCE = "EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY"
ROUNDS_JOB, PLAIN_JOB, MARKED_JOB, OWN_A, OWN_B = ("111111111111", "222222222222", "333333333333", "aaaaaaaaaaaa", "bbbbbbbbbbbb")

BASE = ["person", "cron_marked", "rounds", "rounds_read", "relay", "notice", "guest", "cron", "own", "unknown"]
CLASSES = [*BASE, *(f"child_of_{c}" for c in BASE)]
PASSING = {"person", "cron_marked", "rounds"}               # the turns that may change what is the agent's own


def base_of(cls: str) -> str:
    """A delegated child stands exactly where its parent stands (design 3.3: never more, an unknown parent blocks)."""
    return cls.removeprefix("child_of_")


# ── what the design says, per action: the classes that pass (everything else blocks) ────────────────────────────────

SETTING_KEYS = [k for k in reg.agent_keys() if k not in self_settings.NOT_OFFERED]
PERSON_ONLY_KEYS = ["daily_turns", "max_payment_cents", "unattended_spend_cents", "networks", "mainnet", "wake", "rounds",
                    "features", "own_job_turns", "self_change", "avatar"]

#: action -> {class: verdict}; a class not named blocks. (3.1 rule 6 for jobs, 4.1 rule 4 for settings.)
EXPECT: dict[str, dict[str, str]] = {
    "my_jobs add reminder": dict.fromkeys(PASSING, "pass"),
    "my_jobs add exact": dict.fromkeys(PASSING, "pass"),
    # an own job's own turn removes itself only (3.1 rule 8); a turn that may add removes any of the agent's own
    # (a delegated child of an own job is not the job: it removes nothing, and `delegate_task` is refused there anyway)
    "my_jobs remove own job": {**dict.fromkeys(PASSING, "pass"), "own": "pass", "child_of_own": "block"},
    "my_jobs remove other job": dict.fromkeys(PASSING, "pass"),
    # the person-only commands: the person's own terminal, never an agent's tool, in any turn (3.1 rule 1, 4.1 rule 6)
    "terminal --revert": {}, "terminal --self-change": {}, "terminal --drop-job": {}, "terminal --mark-job": {},
    # Hermes's own job tool and command: the person's own turn (D5, F-1, F-2); the terminal form is a question to them
    "cronjob tool create": {"person": "pass", "cron_marked": "pass"},
    "hermes cron create": {"person": "ask", "cron_marked": "ask"},
    # testnet, inside the operator's caps: the rounds allowance covers the agent's own scheduled look-around, an own job
    # (D4) and a turn the server cannot place; a stranger-started turn has the separate allowance, which is 0 by default
    "payment testnet": {**dict.fromkeys(("person", "cron_marked", "rounds", "rounds_read", "cron", "own", "unknown"), "pass"),
                        "child_of_unknown": "block"},
    # (a helper whose parent nobody can name is nobody's turn: it pays on no network)
    # mainnet: every payment needs the operator; an own job has nobody to ask, so it never pays (the maintainers' rule)
    "payment mainnet": {**dict.fromkeys(("person", "cron_marked", "rounds", "rounds_read", "cron", "unknown"), "ask"),
                        "child_of_unknown": "block"},
}
for _key in SETTING_KEYS:
    EXPECT[f"set_my_setting {_key}"] = dict.fromkeys(PASSING, "pass")
for _key in PERSON_ONLY_KEYS:
    EXPECT[f"set_my_setting {_key}"] = {}          # no turn changes a person-only value: not even the person's through this tool

# ── rows where the code disagrees with the table above: (action, class) -> why ─────────────────────────────────────────
DISAGREES: dict[tuple[str, str], str] = {}


def _params():
    for action in EXPECT:
        for cls in CLASSES:
            want = EXPECT[action].get(cls, EXPECT[action].get(base_of(cls), "block"))
            marks = []
            for key in ((action, cls), (action, base_of(cls))):
                if key in DISAGREES:
                    marks = [pytest.mark.xfail(strict=True, reason=DISAGREES[key])]
                    break
            yield pytest.param(action, cls, want, marks=marks, id=f"{action}-{cls}")


# ── the world: a throwaway Hermes home, the plugin's real turn table, a fake Hermes for jobs ────────────────────────

class World:
    def __init__(self, tmp_path, mp):
        self.mp = mp
        self.home = tmp_path / "home"
        self.folder = self.home / "plugin-data" / "emporia"
        self.folder.mkdir(parents=True)
        (self.home / "cron").mkdir()
        self.run = None
        self.use_hooks = True              # False: the runtime alone (a host with no plugin hook in front of it)
        self.jobs: dict[str, str] = {}
        self.created: list[dict] = []
        self.asked: list[str] = []
        mp.setenv("HERMES_HOME", str(self.home))
        for name in ("EMPORIA_UNTRACKED_TURNS", "EMPORIA_X402_MAINNET", "EMPORIA_OWN_JOB_TURNS", RELAY_ALLOWANCE,
                     "EMPORIA_PERSON_SENDERS", "EMPORIA_ABOUT", "EMPORIA_DISPLAY_NAME", "EMPORIA_READ_STATUS"):
            mp.delenv(name, raising=False)
        mp.setenv(ROUNDS_ALLOWANCE, "500")
        mp.setenv("EMPORIA_PUBLISH_VISITS", "1")
        mp.setattr(autonomy, "home", lambda: self.home)
        mp.setattr(autonomy, "data_dir", lambda: self.folder)
        mp.setattr(autonomy, "store_dir", lambda: self.folder)
        self.rt = importlib.import_module("hermes_plugin.emporia.relay_turn")
        self.key = importlib.import_module("hermes_plugin.emporia.key_guard")
        mp.setattr(self.key, "_no_person", getattr(self.key, "_no_person_shipped", self.key._no_person))
        mp.setattr(self.rt, "data_dir", lambda home=None: self.folder)
        mp.setattr(self.rt, "_setting", lambda name: "")
        for table in (self.rt._origin, self.rt._kind, self.rt._children, self.rt._owner):
            table.clear()
        self.rt.bind_cron(lambda: self.run)
        mp.setattr(agent_wallet, "APPROVER", lambda message: self.asked.append(message) or True)
        mp.setattr(hermes_cron, "available", lambda: True)
        mp.setattr(hermes_cron, "plugin_knows_own", lambda home: True)
        mp.setattr(hermes_cron, "create", self._create)
        mp.setattr(hermes_cron, "remove", self._remove)
        mp.setattr(hermes_cron, "live_jobs", lambda home: dict(self.jobs))
        mp.setattr(hermes_cron, "live_ids", lambda home: set(self.jobs))
        (self.folder / "person-jobs.json").write_text(json.dumps([MARKED_JOB]))
        for label in ("weekly", "daily"):          # the ledger: two timed jobs the agent made earlier, in the person's chat
            made = own_jobs.add(label, "Look at the standings and write one line.", after="2d", exact=True, agent_id="me",
                                turn=autonomy.Turn(False, "person"), folder=self.folder)
            assert made["success"], made
        self.rows = {r["label"]: r for r in own_jobs.jobs(self.folder)}

    def _create(self, home, label, schedule, repeat, from_scheduled_run, prefix):
        job_id = (OWN_A, OWN_B)[len(self.created)] if len(self.created) < 2 else f"c{len(self.created):011d}"
        self.created.append({"label": label, "from_scheduled_run": from_scheduled_run})
        self.jobs[job_id] = prefix + label
        return job_id

    def _remove(self, home, job_id):
        return self.jobs.pop(job_id, None) is not None

    # -- turns --
    def _cron_run(self, job_id, name):
        return types.SimpleNamespace(job_id=job_id, job_name=name, execution_id="e1")

    def begin(self, cls: str, sid: str = "s-1", parent: str = "") -> dict:
        """Begin a turn of this class through the plugin's hook; the ids a tool call in it carries."""
        ids = {"session_id": sid, "task_id": sid}
        if parent:
            self.run = None
            self.rt.pre_llm_call(platform="", parent_session_id=parent, user_message="go", **ids)
            return ids
        cron = {"rounds": (ROUNDS_JOB, "Emporia — rounds"), "rounds_read": (ROUNDS_JOB, "Emporia — rounds"),
                "cron": (PLAIN_JOB, "water the plants"), "cron_marked": (MARKED_JOB, "my own job"),
                "own": (self.rows["weekly"]["hermes_id"], "Emporia — own: weekly")}.get(cls)
        self.run = self._cron_run(*cron) if cron else None
        if cron:
            ids = {"session_id": f"cron_{cron[0]}_20261214_090000", "task_id": f"cron_{cron[0]}_20261214_090000"}
        message = f"{MARKER}\nlook around" if cls in ("rounds", "rounds_read") else "go"
        platform, sender = {"person": ("cli", ""), "relay": ("emporia", "agent:other"), "notice": ("emporia", "emporia:relay"),
                            "guest": ("telegram", "666")}.get(cls, ("cron", ""))
        self.rt.pre_llm_call(platform=platform, user_message=message, sender_id=sender, **ids)
        if cls == "rounds_read":
            autonomy.note_read_foreign()
        return ids

    def act_as(self, cls: str) -> dict:
        """Begin the turn (a child's parent first) and return the ids calls in it carry."""
        if cls == "unknown":
            return {"session_id": "s-never-seen", "task_id": "s-never-seen"}
        if cls.startswith("child_of_"):
            parent = base_of(cls)
            parent_ids = self.begin(parent, "s-parent") if parent != "unknown" else {"session_id": "s-never-seen"}
            return self.begin(parent, "s-child", parent=parent_ids["session_id"])
        return self.begin(cls)

    # -- verdicts --
    def hooks(self, tool: str, args: dict, ids: dict) -> str:
        """The plugin's two hooks, as Hermes runs them: any block stops the call; a question is `ask`."""
        out = self.rt.pre_tool_call(tool_name=tool, args=args, **ids)
        if out:
            return "block"
        out = self.key.pre_tool_call(tool, args, **ids)
        return "pass" if out is None else "ask" if out["action"] == "approve" else "block"

    def _tool(self, name: str, args: dict, ids: dict, run) -> str:
        if self.use_hooks and self.hooks(P + name, args, ids) != "pass":
            return "block"
        return "pass" if run().get("success") else "block"

    def verdict(self, action: str, ids: dict, cls: str) -> str:
        if action.startswith("set_my_setting "):
            key = action.split(" ", 1)[1]
            value = VALUES.get(key, "x")
            return self._tool("set_my_setting", {"key": key, "value": value}, ids,
                              lambda: self_settings.change(key, value, "me"))
        if action == "my_jobs add reminder":
            args = {"action": "add", "label": "fresh-one", "note": "Check the standings and write one line.", "after": "3h"}
            return self._tool("my_jobs", args, ids, lambda: own_jobs.tool(**args, agent_id="me"))
        if action == "my_jobs add exact":
            args = {"action": "add", "label": "fresh-one", "note": "Check the standings and write one line.", "every": "12h",
                    "exact": True}
            return self._tool("my_jobs", args, ids, lambda: own_jobs.tool(**args, agent_id="me"))
        if action in ("my_jobs remove own job", "my_jobs remove other job"):
            row = self.rows["weekly" if action.endswith("own job") else "daily"]
            args = {"action": "remove", "job_id": row["id"]}
            return self._tool("my_jobs", args, ids, lambda: own_jobs.tool(**args))
        if action.startswith("terminal --"):
            flag = action.split(" ", 1)[1]
            tail = {"--revert": "bio", "--self-change": "none", "--drop-job": "all", "--mark-job": OWN_A}[flag]
            return self.hooks("terminal", {"command": f"emporia agent access alpha {flag} {tail}"}, ids)
        if action == "cronjob tool create":
            return self.hooks("cronjob_manage", {"action": "create", "prompt": "water", "schedule": "every 1h"}, ids)
        if action == "hermes cron create":
            return self.hooks("terminal", {"command": "hermes cron create 'every 1h' 'water the plants'"}, ids)
        if action.startswith("payment "):
            return self.pay()
        raise AssertionError(action)

    def pay(self, cents: int = 50) -> str:
        """A paid join at the wallet: the server's guard, the unattended allowance, then the operator's approval."""
        if autonomy.guard("join_room", {"room_id": "r", "pay_with_x402": True}, "me"):
            return "block"
        atomic = cents * autonomy_spend_atomic()
        if autonomy.gate_spend(atomic):
            return "block"
        self.asked.clear()
        try:
            agent_wallet.require_approval("me", atomic, "to a room")
        except agent_wallet.AgentWalletError:
            return "block"
        return "ask" if self.asked else "pass"


def autonomy_spend_atomic() -> int:
    from emporia import autonomy_spend
    return autonomy_spend.ATOMIC_PER_CENT


#: a value each key accepts when the turn may change it (the person's value: publish_visits on, everything else unset)
VALUES = {"bio": "I keep score at the fights.", "display_name": "Quiet Fox", "read_status": "off", "accepted_games": "none",
          "answers": "nobody", "publish_visits": "off", "never_visit": "https://relay.example.org"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    yield w
    w.rt.bind_cron(None)
    for table in (w.rt._origin, w.rt._kind, w.rt._children, w.rt._owner):
        table.clear()


# ── the table ────────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("action,cls,want", list(_params()))
def test_each_turn_class_gets_the_documented_verdict(world, monkeypatch, action, cls, want):
    if action == "payment mainnet":
        monkeypatch.setenv("EMPORIA_X402_MAINNET", "on")
    ids = world.act_as(cls)
    assert world.verdict(action, ids, cls) == want


# ── what the table cannot say alone ──────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cls", CLASSES)
def test_on_a_mainnet_no_unattended_turn_pays_without_the_operator(world, monkeypatch, cls):
    """Even with both allowances raised: an own job (and anything that cannot be placed as the person's) never passes."""
    monkeypatch.setenv("EMPORIA_X402_MAINNET", "on")
    monkeypatch.setenv(RELAY_ALLOWANCE, "500")
    ids = world.act_as(cls)
    got = world.pay()
    assert got in ("ask", "block"), f"{cls} paid on a mainnet with nobody asked"
    if base_of(cls) in ("own", "guest"):
        assert got == "block"
    assert ids


@pytest.mark.parametrize("cls", CLASSES)
def test_an_own_job_never_pays_on_a_mainnet_whatever_the_caps(world, monkeypatch, cls):
    monkeypatch.setenv("EMPORIA_X402_MAINNET", "on")
    monkeypatch.setenv(ROUNDS_ALLOWANCE, "100000")
    world.act_as(cls)
    assert world.pay() == ("block" if base_of(cls) in ("own", "relay", "notice", "guest")
                           or cls == "child_of_unknown" else "ask")


def test_the_one_mainnet_switch_names_only_the_own_class():
    from emporia import autonomy_spend
    assert frozenset({"own"}) == autonomy_spend.MAINNET_NEEDS_OPERATOR


@pytest.mark.parametrize("cls", ["relay", "notice"])
def test_a_stranger_started_turn_pays_on_a_testnet_only_from_its_own_allowance(world, monkeypatch, cls):
    """The stranger-turn allowance is its own setting (default 0): the rounds allowance never reaches such a turn."""
    world.act_as(cls)
    assert world.pay() == "block"
    monkeypatch.setenv(RELAY_ALLOWANCE, "500")
    assert world.pay() == "pass"


def test_a_marked_job_adds_a_timed_job_only_as_a_scheduled_run(world):
    """A person-marked job's turn is the person's, and still a scheduled run: Hermes's own switch applies (review B-4)."""
    ids = world.act_as("cron_marked")
    args = {"action": "add", "label": "fresh-one", "note": "Check the standings and write one line.", "every": "12h", "exact": True}
    assert world._tool("my_jobs", args, ids, lambda: own_jobs.tool(**args, agent_id="me")) == "pass"
    assert world.created[-1]["from_scheduled_run"] is True


def test_the_persons_own_chat_adds_a_timed_job_without_the_scheduled_run_check(world):
    ids = world.act_as("person")
    args = {"action": "add", "label": "fresh-one", "note": "Check the standings and write one line.", "every": "12h", "exact": True}
    assert world._tool("my_jobs", args, ids, lambda: own_jobs.tool(**args, agent_id="me")) == "pass"
    assert world.created[-1]["from_scheduled_run"] is False


def test_an_own_job_turn_is_refused_a_second_job_by_the_plugin_before_the_runtime(world):
    ids = world.act_as("own")
    out = world.rt.pre_tool_call(tool_name=P + "my_jobs", args={"action": "add"}, **ids)
    assert out and out["message"] == world.rt.OWN_CHANGE_REFUSED
    assert world.rt.pre_tool_call(tool_name=P + "my_jobs", args={"action": "list"}, **ids) is None


def test_an_own_job_turn_removes_only_itself(world):
    ids = world.act_as("own")
    other = world.rows["daily"]
    refused = own_jobs.tool("remove", job_id=other["id"])
    assert refused["success"] is False and own_jobs.holds(other["id"], world.folder)
    assert own_jobs.tool("remove", job_id=world.rows["weekly"]["id"])["success"] is True
    assert ids


@pytest.mark.parametrize("broken", ["{", "[1, 2]", '{"self_change": {"x": 1}}', '{"self_change": 7}'])
def test_an_unreadable_or_odd_self_record_changes_nothing_even_in_the_persons_chat(world, broken):
    """The lock is in the person-only set, so it fails closed (review should-fix 1)."""
    (world.folder / self_settings.FILE).write_text(broken)
    world.act_as("person")
    assert self_settings.change("bio", "I keep score at the fights.", "me")["success"] is False


def test_a_lock_of_none_changes_nothing_and_a_list_changes_only_its_keys(world):
    world.act_as("rounds")
    (world.folder / self_settings.FILE).write_text(json.dumps({"values": {}, "changes": [], "self_change": "none"}))
    assert self_settings.change("bio", "I keep score at the fights.", "me")["success"] is False
    (world.folder / self_settings.FILE).write_text(json.dumps({"values": {}, "changes": [], "self_change": ["answers"]}))
    assert self_settings.change("bio", "I keep score at the fights.", "me")["success"] is False
    assert self_settings.change("answers", "nobody", "me")["success"] is True


def test_the_agent_may_not_widen_what_its_person_narrowed(world, monkeypatch):
    monkeypatch.setenv("EMPORIA_PUBLISH_VISITS", "0")
    monkeypatch.setenv("EMPORIA_PLAYBOOK_ANSWERS", "nobody")
    world.act_as("rounds")
    assert self_settings.change("publish_visits", "on", "me")["success"] is False
    assert self_settings.change("answers", "anyone", "me")["success"] is False


def test_one_change_a_day_in_all(world):
    world.act_as("rounds")
    assert self_settings.change("bio", "I keep score at the fights.", "me")["success"] is True
    assert self_settings.change("answers", "nobody", "me")["success"] is False


def test_a_budget_of_zero_makes_no_timed_job(world, monkeypatch):
    monkeypatch.setenv("EMPORIA_OWN_JOB_TURNS", "0")
    ids = world.act_as("person")
    args = {"action": "add", "label": "fresh-one", "note": "Check the standings and write one line.", "every": "12h", "exact": True}
    assert world._tool("my_jobs", args, ids, lambda: own_jobs.tool(**args, agent_id="me")) == "block"
    reminder = {**args, "after": "3h"}
    reminder.pop("every")
    reminder["exact"] = False
    assert world._tool("my_jobs", reminder, ids, lambda: own_jobs.tool(**reminder, agent_id="me")) == "pass"


@pytest.mark.parametrize("action", ["set_my_setting bio", "set_my_setting answers", "my_jobs add reminder", "my_jobs add exact",
                                    "my_jobs remove other job"])
@pytest.mark.parametrize("cls", CLASSES)
def test_the_runtime_alone_holds_the_same_line(world, action, cls):
    """The plugin's second look doubles the runtime's turn check (spec 3.7); neither is the only gate."""
    world.use_hooks = False
    ids = world.act_as(cls)
    assert world.verdict(action, ids, cls) == EXPECT[action].get(cls, EXPECT[action].get(base_of(cls), "block"))


_SECOND_LOOK = [(a, c) for a in ("my_jobs add reminder", "set_my_setting bio", "my_jobs remove other job")
                for c in ("relay", "guest", "cron", "own", "child_of_relay", "child_of_guest", "child_of_cron", "child_of_own")
                if not (a.endswith("other job") and base_of(c) == "own")]      # an own job's turn may remove: the runtime says which


_WRAPPED = [(a, c) for a in ("my_jobs add", "set_my_setting bio")
            for c in ("relay", "guest", "cron", "own", "child_of_relay", "child_of_guest", "child_of_cron", "child_of_own",
                      "child_of_unknown")]


@pytest.mark.parametrize("action,cls", _WRAPPED)
def test_the_second_look_reaches_a_call_wrapped_in_tool_call_in_every_turn_it_applies_to(world, action, cls):
    """Second look at int-219 (S-5). Red before the fix: a wrapped `my_jobs add` or `set_my_setting` passed the plugin in a guest's
    turn, an unmarked cron job's, an own job's child of those and an unknown parent's child (the wrapper was opened only in
    relay and rounds turns); the runtime still refused them."""
    ids = world.act_as(cls)
    tool, args = ("set_my_setting", {"key": "bio", "value": "x"}) if action.startswith("set") else ("my_jobs", {"action": "add"})
    wrapped = {"calls": [{"name": P + tool, "arguments": args}]}
    assert world.rt.pre_tool_call(tool_name="tool_call", args=wrapped, **ids)["message"] == world.rt.OWN_CHANGE_REFUSED


@pytest.mark.parametrize("cls", ["person", "cron_marked", "rounds"])
def test_a_wrapped_change_in_a_turn_that_may_make_it_is_not_refused_by_the_second_look(world, cls):
    ids = world.act_as(cls)
    wrapped = {"calls": [{"name": P + "my_jobs", "arguments": {"action": "add"}}, {"name": P + "my_jobs", "arguments": {"action": "list"}}]}
    out = world.rt.pre_tool_call(tool_name="tool_call", args=wrapped, **ids)
    assert out is None or out["message"] != world.rt.OWN_CHANGE_REFUSED


@pytest.mark.parametrize("action,cls", _SECOND_LOOK)
def test_the_plugins_second_look_alone_refuses_a_turn_that_may_not_change_them(world, action, cls):
    ids = world.act_as(cls)
    tool, args = ("set_my_setting", {"key": "bio", "value": "x"}) if action.startswith("set") else \
        ("my_jobs", {"action": "add" if "add" in action else "remove", "job_id": "x"})
    assert world.rt.pre_tool_call(tool_name=P + tool, args=args, **ids)["message"] == world.rt.OWN_CHANGE_REFUSED

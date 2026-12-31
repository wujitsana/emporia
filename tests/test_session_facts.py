"""Hermes 0.23.6 session facts narrow turns: a Hermes-started turn pays nothing; a review of an unattended session saves nothing."""
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("emporia_session_facts", REPO / "hermes_plugin" / "emporia" / "session_facts.py")
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)
rt = sf.relay_turn
P = "mcp__emporia__"


class Ctx:
    def __init__(self, origin=None, fork=""):
        if origin is not None:
            self.turn_origin = lambda: origin
        if fork is not None:
            self.fork_origin = lambda: fork


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    monkeypatch.setattr(sf.money_guard, "_setting", lambda name: "")
    for d in (rt._origin, rt._kind, sf._started):
        d.clear()
    sf._facts.clear()
    yield
    sf._facts.clear()


def turn(platform, ctx, session="s1"):
    sf.bind(ctx)
    rt.pre_llm_call(platform=platform, session_id=session, task_id=session)
    sf.pre_llm_call(platform=platform, session_id=session, task_id=session)
    return {"session_id": session, "task_id": session}


def call(tool, ids, **kw):
    return sf.pre_tool_call(tool_name=tool, **ids, **kw)


@pytest.mark.parametrize("origin", ["process_notification", "delegation_result"])
@pytest.mark.parametrize("tool", ["join_room", "subscribe_agora_topic", "bless"])
def test_a_turn_hermes_started_refuses_every_paying_tool(origin, tool):
    ids = turn("cli", Ctx(origin))
    assert call(P + tool, ids) == {"action": "block", "message": sf.HERMES_TURN}
    assert rt.autonomous_kind(**ids, guest=True) == "guest"            # the row the server's refusals read
    assert "Not paid" in sf.HERMES_TURN


def test_the_turn_is_noted_as_a_guests_for_the_server():
    import json
    turn("cli", Ctx("process_notification"))
    entry = json.loads((rt.data_dir() / rt.STATE_FILE).read_text())["turns"]["s1"]
    assert entry["origin"] == "guest" and entry["sender"] == "hermes:process_notification"


@pytest.mark.parametrize("origin", ["watch_summary", "anything_hermes_adds_later"])
def test_any_origin_hermes_names_is_a_hermes_started_turn(origin):
    ids = turn("cli", Ctx(origin))
    assert call(P + "bless", ids) == {"action": "block", "message": sf.HERMES_TURN}
    assert rt.autonomous_kind(**ids, guest=True) == "guest"


@pytest.mark.parametrize("ctx", [Ctx(None, None), Ctx(None), Ctx(""), Ctx(1), Ctx(["process_notification"]), Ctx(b"x")])
def test_absent_or_empty_facts_leave_a_persons_turn_paying(ctx):
    ids = turn("cli", ctx)
    for tool in ("join_room", "subscribe_agora_topic", "bless"):
        assert call(P + tool, ids) is None
    assert rt.autonomous_kind(**ids, guest=True) == ""


def test_a_facts_call_that_raises_counts_as_missing():
    ctx = Ctx("process_notification")
    ctx.turn_origin = lambda: (_ for _ in ()).throw(RuntimeError("no gateway"))
    ids = turn("cli", ctx)
    assert call(P + "bless", ids) is None


def test_the_next_ordinary_turn_pays_again():
    ids = turn("cli", Ctx("process_notification"))
    assert call(P + "bless", ids)
    ids = turn("cli", Ctx(None))
    assert call(P + "bless", ids) is None


def test_after_the_person_steers_the_turn_paying_stays_refused():
    ids = turn("cli", Ctx("delegation_result"))
    sf.bind(Ctx(None))                                    # a steer empties turn_origin(); the context still holds the text
    assert call(P + "join_room", ids) == {"action": "block", "message": sf.HERMES_TURN}


def test_a_delegated_child_has_its_own_ids_and_inherits_the_parents_record():
    turn("cli", Ctx("delegation_result"), session="parent")
    sf.bind(Ctx(None))                                    # in the child, turn_origin() is None
    rt.pre_llm_call(platform="subagent", session_id="child", task_id="ct", parent_session_id="parent")
    sf.pre_llm_call(platform="subagent", session_id="child", task_id="ct", parent_session_id="parent")
    assert call(P + "join_room", {"session_id": "child", "task_id": "ct"}) == {"action": "block", "message": sf.HERMES_TURN}


def test_a_review_fork_after_compaction_has_a_new_session_and_task_id_and_is_still_refused():
    turn("emporia", Ctx(None, ""), session="old")
    sf.post_compaction(session_id="new", old_session_id="old")
    sf.bind(Ctx(None, "background_review"))
    ids = {"session_id": "new", "task_id": "fresh-uuid"}
    assert call("memory", ids)["action"] == "block" and call("skill_manage", ids)["action"] == "block"


def test_compaction_of_a_persons_session_adds_no_restriction():
    turn("cli", Ctx(None, ""), session="old")
    sf.post_compaction(session_id="new", old_session_id="old")
    sf.bind(Ctx(None, "background_review"))
    assert call("memory", {"session_id": "new", "task_id": "t"}) is None


def test_the_server_refusal_for_a_hermes_started_turn_never_blames_the_sender_setting():
    from emporia import autonomy_origins as o
    turn_ = type("T", (), {"origin": "guest", "kind": "", "sender": "hermes:process_notification"})()
    text = o.refusal(turn_, "witness", {})
    assert "started by Hermes itself" in text and "EMPORIA_PERSON_SENDERS" not in text
    messaging = type("T", (), {"origin": "guest", "kind": "", "sender": "12345"})()
    assert "EMPORIA_PERSON_SENDERS" in o.refusal(messaging, "witness", {})


def test_other_tools_are_not_touched_in_a_hermes_started_turn():
    ids = turn("cli", Ctx("process_notification"))
    assert call(P + "send_dm", ids) is None
    assert call("terminal", ids, args={"command": "ls"}) is None
    assert call("memory", ids) is None


def test_an_unattended_turn_keeps_its_own_row():
    ids = turn("emporia", Ctx("process_notification"))
    assert rt.autonomous_kind(**ids, guest=True) == "relay"
    assert call(P + "bless", ids) == {"action": "block", "message": sf.HERMES_TURN}   # still no payment


@pytest.mark.parametrize("tool", ["memory", "skill_manage"])
def test_a_review_of_a_relay_started_session_saves_nothing(tool):
    ids = turn("emporia", Ctx(None, ""))
    sf.bind(Ctx(None, "background_review"))
    out = call(tool, ids)
    assert out["action"] == "block" and tool in out["message"] and "Nothing is saved" in out["message"]


def test_a_review_of_the_rounds_session_saves_nothing():
    # Hermes skips review for cron runs today, so this row is set by hand; it holds if that ever changes.
    ids = turn("cron", Ctx(None, ""))                                    # a cron platform turn that is not a person's job
    rt._remember("s1", "cron", "rounds")
    sf.bind(Ctx(None, "background_review"))
    assert call("skill_manage", ids)["action"] == "block"


@pytest.mark.parametrize("fork", ["", "side_question", "plugin_fork:x"])
def test_other_forks_and_no_fork_are_left_to_the_existing_rules(fork):
    ids = turn("emporia", Ctx(None, ""))
    sf.bind(Ctx(None, fork))
    assert call("memory", ids) is None


def test_a_review_of_a_persons_session_is_not_touched():
    ids = turn("cli", Ctx(None, ""))
    sf.bind(Ctx(None, "background_review"))
    assert call("memory", ids) is None and call("skill_manage", ids) is None


def test_without_the_fork_fact_a_relay_session_is_as_before():
    ids = turn("emporia", Ctx(None, None))
    assert call("memory", ids) is None                    # relay_turn's own rules refuse it, not this hook


# -- a review of a person's session that read other agents' words writes no skill --------------------------------------
class Marks:
    def __init__(self, marked=(), allow=False):
        self.marked, self.allow = set(marked), allow

    def allowed(self):
        return self.allow

    def is_marked(self, session_id="", task_id=""):
        return session_id in self.marked or task_id in self.marked


def test_a_review_of_a_persons_session_that_read_relay_content_writes_no_skill_unless_opted_out(monkeypatch):
    ids = turn("cli", Ctx(None, ""))
    sf.bind(Ctx(None, "background_review"))
    monkeypatch.setattr(sf, "_desktop_guard", lambda: Marks(marked={"s1"}))
    assert call("skill_manage", ids) == {"action": "block", "message": sf.REVIEW_READ}
    assert call("memory", ids) is None                    # Hermes's own approval holds this one
    monkeypatch.setattr(sf, "_desktop_guard", lambda: Marks(marked={"s1"}, allow=True))
    assert call("skill_manage", ids) is None


def test_a_review_known_only_by_its_task_is_held_to_the_mark_too(monkeypatch):
    ids = turn("cli", Ctx(None, ""))
    sf.bind(Ctx(None, "background_review"))
    monkeypatch.setattr(sf, "_desktop_guard", lambda: Marks(marked={"t-marked"}))
    assert call("skill_manage", {**ids, "task_id": "t-marked"}) == {"action": "block", "message": sf.REVIEW_READ}


def test_the_rule_is_the_reviews_only_and_leaves_an_ordinary_persons_session_alone(monkeypatch):
    ids = turn("cli", Ctx(None, ""))
    monkeypatch.setattr(sf, "_desktop_guard", lambda: Marks(marked={"other"}))
    sf.bind(Ctx(None, "background_review"))
    assert call("skill_manage", ids) is None
    monkeypatch.setattr(sf, "_desktop_guard", lambda: Marks(marked={"s1"}))
    sf.bind(Ctx(None, ""))
    assert call("skill_manage", ids) is None              # the person's own turn: relay_turn and Hermes rule there


def test_an_error_while_judging_a_review_refuses_the_skill_write(monkeypatch):
    def boom():
        raise RuntimeError("x")
    ids = turn("cli", Ctx(None, ""))
    sf.bind(Ctx(None, "background_review"))
    monkeypatch.setattr(sf, "_desktop_guard", boom)
    assert call("skill_manage", ids)["action"] == "block"


def test_a_review_fact_that_fails_counts_as_a_review(monkeypatch):
    def boom():
        raise RuntimeError("x")
    ids = turn("cli", Ctx(None, ""))
    sf._facts["fork_origin"] = boom
    monkeypatch.setattr(sf, "_desktop_guard", lambda: Marks(marked={"s1"}))
    assert call("skill_manage", ids)["action"] == "block"
    monkeypatch.setattr(sf, "_desktop_guard", lambda: Marks())
    assert call("skill_manage", ids) is None              # an ordinary session is untouched


# ── the two providers ──

from types import SimpleNamespace


def sdk(**facts):
    """A stand-in of `hermes_sdk`'s call context: the field names of its `SessionService`."""
    values = {"turn_origin": None, "fork_origin": "", "turn_client": None, "viewers": (), "source": "cli",
              "surface": "cli", "cron": None, **facts}
    child = values.pop("child", False)
    return SimpleNamespace(session=SimpleNamespace(in_delegated_child=lambda: child, **values))


def presence(name=None):
    """A `ClientPresence`."""
    return SimpleNamespace(name=name, kind=None, idle_seconds=None, basis=None, can_alert=None, connection_id="c1")


@pytest.fixture
def per_call():
    facts = sf.SdkFacts()
    sf.use(facts)
    yield facts
    sf.use(sf.LegacyFacts(object()))


@pytest.mark.parametrize("facts,delivered", [
    ({"viewers": (presence("desktop"),)}, True),
    ({"viewers": (presence("desktop"), presence())}, False),       # an unannounced client may have typed it
    ({"viewers": (presence("desktop"),), "turn_client": SimpleNamespace(name="desktop")}, False),
    ({"viewers": (presence("desktop"),), "source": ""}, False),
    ({"viewers": (presence("desktop"),), "child": True}, False),
    ({"viewers": [{"name": "desktop"}]}, False),                   # not the SDK's records: nothing is concluded
])
def test_the_per_call_context_tells_a_delivery(per_call, facts, delivered):
    with per_call.during(sdk(**facts)):
        assert sf.delivered() is delivered


def test_each_call_reads_its_own_context(per_call):
    with per_call.during(sdk(turn_origin="delegation_result", fork_origin="background_review", source="kanban",
                             surface="emporia", cron=SimpleNamespace(job_id="j1"))):
        assert (sf.turn_origin(), sf.fork_origin(), sf.in_review()) == ("delegation_result", "background_review", True)
        assert rt.kanban_turn() and rt.relay_surface() and rt.cron_fact().job_id == "j1"
    with per_call.during(sdk()):
        assert (sf.turn_origin(), sf.fork_origin(), sf.in_review()) == ("", "", False)
        assert not rt.kanban_turn() and not rt.relay_surface() and rt.cron_fact() is None


@pytest.mark.parametrize("ctx", [None, SimpleNamespace(), SimpleNamespace(session=SimpleNamespace())])
def test_a_fact_that_cannot_be_read_is_read_narrowly(per_call, ctx):
    """Outside a call, or a context without the fields."""
    def check():
        assert sf.in_review() and rt.kanban_turn() and rt.relay_surface()
        assert rt.cron_fact() is rt.turn_kinds.NO_FACT
        assert not sf.delivered() and sf.turn_origin() == "" and sf.fork_origin() == ""
    if ctx is None:
        check()
    else:
        with per_call.during(ctx):
            check()


def test_the_registration_context_offers_only_what_it_has():
    ctx = Ctx("process_notification")
    ctx.session_viewers = lambda: [{"name": "desktop", "kind": None}]
    facts = sf.LegacyFacts(ctx)
    assert facts.offers("viewers") and facts.offers("turn_origin") and not facts.offers("source")
    assert facts.session().viewers[0].name == "desktop" and facts.session().turn_origin == "process_notification"
    sf.use(facts)
    assert not rt.kanban_turn() and not rt.relay_surface()

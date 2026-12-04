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


@pytest.mark.parametrize("ctx", [Ctx(None, None), Ctx(None), Ctx(""), Ctx("steer"), Ctx("goal_continuation")])
def test_absent_or_other_facts_leave_a_persons_turn_paying(ctx):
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


def test_a_delegated_child_reads_the_record_its_parents_turn_left():
    ids = turn("cli", Ctx("delegation_result"))
    sf.bind(Ctx(None))                                    # in the child, turn_origin() is None
    assert call(P + "join_room", ids) == {"action": "block", "message": sf.HERMES_TURN}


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
def test_a_review_of_a_relay_started_session_saves_nothing(tool, monkeypatch):
    monkeypatch.setenv("EMPORIA_RELAY_TURN_TOOLS", "all")                # the person allowed everything: still refused
    ids = turn("emporia", Ctx(None, ""))
    sf.bind(Ctx(None, "background_review"))
    out = call(tool, ids)
    assert out["action"] == "block" and tool in out["message"] and "Nothing is saved" in out["message"]


def test_a_review_of_the_rounds_session_saves_nothing():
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

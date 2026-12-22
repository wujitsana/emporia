"""The bridge's two steps for a finished or held table, done with no model turn: it hands a held table its round (B-LOST-4)
and signs a lapse for a game the clock ended against its agent (B-DUE-4). The bridge object is driven with fakes here: nothing
is sent over a network."""
from __future__ import annotations

import contextlib

import pytest
from emporia import autoreveal
from emporia.mcp_tools import sessions as tools

#: Under the real round rules (tests/test_beacon_rules_baseline.py): nothing here needs them off.
pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _auto(**kw) -> autoreveal.AutoReveal:
    return autoreveal.AutoReveal("me", table=lambda: None, lore=lambda: None, local=lambda: ([], False),
                                 log=lambda *a, **k: None, **kw)


def test_the_bridge_hands_held_tables_their_round_by_itself_and_looks_only_now_and_then():
    """B-LOST-4: each periodic pass asks the agent's own tool to hand over the round of the tables the relay holds, at most
    once per `HELD_LOOK_EVERY_S`; a tool that raises, a bridge with the step turned off and one with no such tool send nothing
    and never raise."""
    clock, calls = _Clock(), []

    def held() -> int:
        calls.append(clock.now)
        return 2
    auto = _auto(held=held, clock=clock)
    auto.look()
    auto.look()
    assert calls == [1000.0], "a second pass inside the pause does not ask again"
    clock.now += autoreveal.HELD_LOOK_EVERY_S + 1
    auto.look()
    assert calls == [1000.0, 1000.0 + autoreveal.HELD_LOOK_EVERY_S + 1]
    assert auto.hand_over_held() == 0, "inside the pause again"

    def boom() -> int:
        raise RuntimeError("the relay is down")
    assert _auto(held=boom, clock=clock).hand_over_held() == 0
    assert _auto(clock=clock).hand_over_held() == 0
    assert _auto(held=held, clock=clock, is_on=lambda: False).hand_over_held() == 0


def test_the_agents_tool_hands_over_the_round_of_each_held_running_table_it_plays(monkeypatch):
    """B-LOST-4: `_hand_over_held` lists the agent's own running tables and gives each to `_hand_over_round`, which sends only
    a round the relay says it holds (`rand_client.round_proof_due`) and drand's own signature proves; it counts the sent ones,
    and a relay that answers an error, or one that cannot be asked, is zero and never an exception."""
    asked, handed = [], []

    class Answer:
        def __init__(self, code, body):
            self.status_code, self._body = code, body

        def json(self):
            return self._body

    sessions = [{"session_id": "s1"}, {"session_id": "s2"}, "not a session"]
    monkeypatch.setattr(tools.ms, "_base", lambda: "http://relay.invalid")
    monkeypatch.setattr(tools.ms, "_bearer_request",
                        lambda method, url, **kw: asked.append((method, url, kw.get("params"))) or Answer(200, {"sessions": sessions}))
    monkeypatch.setattr(tools, "_hand_over_round", lambda aid, sess: handed.append(sess["session_id"]) or sess["session_id"] == "s2")
    assert tools._hand_over_held("me") == 1 and handed == ["s1", "s2"]
    assert asked == [("get", "http://relay.invalid/agents/me/sessions", {"status": "active", "limit": 20})]
    monkeypatch.setattr(tools.ms, "_bearer_request", lambda *a, **k: Answer(500, {}))
    assert tools._hand_over_held("me") == 0

    def down(*a, **k):
        raise OSError("unreachable")
    monkeypatch.setattr(tools.ms, "_bearer_request", down)
    assert tools._hand_over_held("me") == 0


def test_a_held_table_of_the_list_is_read_whole_so_its_hand_over_can_sign_its_place_in_the_log(monkeypatch):
    """B-LOST-4, B-WITNESS-1: the list of an agent's tables carries no `log_head`, and a hand-over with no head signs
    nothing, so the periodic pass sent no round at all (audit 12-22). A row the relay holds for a round is read as
    `GET /sessions/{id}` first, and the real `_hand_over_round` then has a witness: it reaches drand for the round. A row
    that is not held is not read again."""
    from emporia import rand_client, turn_witness
    held = {"session_id": "s1", "status": "active", "participants": ["me", "you"], "step_number": 3,
            "state": {"data": {"rand": {}}, "metadata": {"beacon_hold": {"round": 77}}}}
    plain = {"session_id": "s2", "status": "active", "participants": ["me", "you"], "state": {"data": {}, "metadata": {}}}
    assert rand_client.round_proof_due(held) == 77 and rand_client.round_proof_due(plain) is None
    asked: list[str] = []

    class Answer:
        def __init__(self, body):
            self.status_code, self._body = 200, body

        def json(self):
            return self._body

    def request(method, url, **kw):
        asked.append(url.rsplit("/", 2)[-2] + "/" + url.rsplit("/", 1)[-1])
        if url.endswith("/agents/me/sessions"):
            return Answer({"sessions": [held, plain]})
        return Answer({**held, "log_head": "ab" * 32})
    reached: list[tuple] = []
    monkeypatch.setattr(tools.ms, "_base", lambda: "http://relay.invalid")
    monkeypatch.setattr(tools.ms, "_bearer_request", request)
    monkeypatch.setattr(tools, "_relay_says", lambda base, aid, flag: True)
    monkeypatch.setattr(tools, "_PROOFS_SENT", set())
    monkeypatch.setattr(turn_witness, "latest_round", lambda now=None, get=None: 80)
    kept: dict = {}

    @contextlib.contextmanager
    def record():
        yield kept
    monkeypatch.setattr(tools, "_rand_store", lambda aid, sid: record)      # the secret record, in memory here
    from emporia import beacon
    monkeypatch.setattr(beacon, "fetch", lambda rnd, get: reached.append(("drand", rnd)))      # None: nothing is sent on
    assert tools._hand_over_held("me") == 0
    assert asked == ["me/sessions", "sessions/s1"], "the held table is read whole, the other is not"
    assert reached == [("drand", 77)], "with the head of the log the hand-over has its witness and goes on to drand"


def _completed(winner: str, termination: str = "timeout") -> dict:
    return {"type": "session_completed", "session_id": "gx1", "module_type": "emporia:bargain:v2",
            "outcome": {"termination": termination, "winner": winner}}


def test_a_game_the_clock_ended_against_the_agent_gets_its_lapse_signed_once_and_the_frame_goes_on():
    """B-DUE-4: the relay's `session_completed` for a timeout against this agent asks its own tool to sign a lapse (which
    signs only when the miss was its own); a game it won, or that ended another way, asks nothing; once sent it is not asked again;
    the frame is never taken from the model (`frame` answers False)."""
    asked = []
    auto = _auto(lapse=lambda sid: asked.append(sid) or "sent")
    assert auto.frame(_completed("them")) is False and asked == ["gx1"]
    assert auto.frame(_completed("them")) is False and asked == ["gx1"], "sent once"
    other = _auto(lapse=lambda sid: asked.append(sid) or "sent")
    assert other.frame(_completed("me")) is False and other.frame(_completed("them", "forfeit")) is False
    assert asked == ["gx1"], "a game it won, or an end that was not the clock's, asks nothing"
    again = _auto(lapse=lambda sid: asked.append(sid) or "failed")
    again.frame(_completed("them"))
    again.frame(_completed("them"))
    assert asked == ["gx1", "gx1", "gx1"], "a lapse that could not be sent is tried again on the next frame"

    noted = []
    first = _auto(ended=lambda sid: noted.append(sid) or "noted", lapse=lambda sid: "nothing")
    first.frame(_completed("them"))
    first.frame(_completed("me"))
    assert noted == ["gx1", "gx1"], "the end is noted at every `session_completed` frame (the note keeps the first), a loss or not"

    def boom(sid):
        raise RuntimeError("no")
    assert _auto(lapse=boom).frame(_completed("them")) is False
    assert _auto().frame(_completed("them")) is False
    assert _auto(lapse=lambda sid: asked.append("off") or "sent", is_on=lambda: False).frame(_completed("them")) is False
    assert "off" not in asked

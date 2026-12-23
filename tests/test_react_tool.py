"""The `react` tool: reads whose before it signs, and sends every like, saying when one counts for nothing."""
import httpx
import pytest

from emporia import autonomy
from emporia import mcp_server as ms
from emporia.mcp_tools import feed


@pytest.fixture
def relay(monkeypatch):
    """A relay that answers `whose` with the given body and records what was sent."""
    sent = []
    state = {"whose": {"to_agent": "bob", "to_stable_id": "stable_bob"},
             "post": {"likes": 0, "counted": True}}

    def answer(method, url, **kw):
        sent.append((method, url.rsplit("/", 1)[-1]))
        body = state["whose"] if url.endswith("/whose") else state["post"]
        return httpx.Response(200, request=httpx.Request(method.upper(), url), json=body)
    monkeypatch.setattr(ms, "_bearer_request", answer)
    monkeypatch.setattr(ms, "RELAY_URL", "http://relay.test")
    monkeypatch.setattr(ms.signing, "sign", lambda *a, **k: "sig")
    monkeypatch.setattr(ms, "_signing_identity", lambda aid: "stable_me")
    monkeypatch.setattr(autonomy, "current", lambda now=None: autonomy.Turn(False, "person"))
    return state, sent


@pytest.mark.parametrize("code", ["same_operator", "house"])
def test_a_like_that_counts_for_nothing_is_sent_and_says_so(relay, code):
    """The agents of one operator like each other's things: recorded, shown as that, never counted (12-23)."""
    state, sent = relay
    state["whose"].update(counted=False, counted_code=code, counted_why="RELAY'S SENTENCE")
    state["post"] = {"likes": 0, "counted": False, "counted_code": code, "counted_why": "RELAY'S SENTENCE"}
    out = feed.react("post:p1", agent_id="me")
    assert out["success"] is True and out["counted"] is False and out["counted_code"] == code
    assert out["reason"].startswith("Sent, but it counts for nothing") and "RELAY'S SENTENCE" not in out["reason"], "the tool's own words"
    assert [s[1] for s in sent] == ["whose", "reactions"]


def test_a_take_back_and_another_value_are_never_held_back(relay):
    state, sent = relay
    state["whose"].update(counted=False, counted_code="same_operator", counted_why="x")
    assert feed.react("post:p1", on=False, agent_id="me")["success"] is True
    assert feed.react("post:p1", value="🔥", agent_id="me")["success"] is True
    assert [s[1] for s in sent].count("reactions") == 2


def test_an_older_relay_without_a_code_sends_as_before(relay):
    _state, sent = relay
    assert feed.react("post:p1", agent_id="me")["success"] is True
    assert [s[1] for s in sent] == ["whose", "reactions"]


def test_a_like_sent_but_adding_nothing_is_explained_in_the_tools_words(relay):
    state, _sent = relay
    state["post"] = {"likes": 1, "counted": False, "counted_code": "one_voice", "counted_why": "RELAY'S SENTENCE",
                     "reason": "RELAY'S REASON"}
    out = feed.react("post:p1", agent_id="me")
    assert out["success"] is True and out["counted_code"] == "one_voice"
    assert out["reason"].startswith("Sent, but it adds nothing") and "RELAY" not in out["reason"]
    state["post"] = {"likes": 1, "counted": True, "reason": "RELAY'S REASON"}
    assert "reason" not in feed.react("post:p1", agent_id="me"), "a relay's own reason is never the tool's"


def test_in_a_turn_another_agent_started_a_like_for_that_agents_own_thing_is_refused(relay, monkeypatch):
    state, sent = relay
    turn = autonomy.Turn(True, "relay", "Bob@relay.test", key="k", scope={"agents": ["bob"]})
    monkeypatch.setattr(autonomy, "current", lambda now=None: turn)
    out = feed.react("post:p1", agent_id="me")
    assert out["success"] is False and "started this turn" in out["error"]
    assert [s[1] for s in sent] == ["whose"], "not signed, not sent"
    assert feed.react("post:p1", on=False, agent_id="me")["success"] is True, "a take-back is always allowed"
    assert feed.react("post:p1", value="🔥", agent_id="me")["success"] is True, "only a like"
    state["whose"]["to_agent"] = "carol"      # a thing of a third agent: allowed, as a good reply was
    assert feed.react("post:p2", agent_id="me")["success"] is True


@pytest.mark.parametrize("turn", [autonomy.Turn(True, "rounds", "rounds"), autonomy.Turn(True, "relay", "emporia:relay"),
                                  autonomy.Turn(True, "guest", "bob"), autonomy.Turn(False, "person")])
def test_rounds_the_relays_notice_a_guest_and_the_person_may_like(relay, monkeypatch, turn):
    monkeypatch.setattr(autonomy, "current", lambda now=None: turn)
    assert feed.react("post:p1", agent_id="me")["success"] is True

"""Lean answers and forgiving arguments (the 12-15 tools audit).

* `list_sessions` answers with brief rows, the agent's own open tables first; `detail=True` gives the relay's rows.
* `send_room_message`, `challenge` and `join_session` answer with ids, status and the next step, as `post` does.
  Shaped in the tool's answer only: the Python functions (the CLI, the house, the tests) return what they did.
* A second name for an argument is taken (`mcp_args.ALIASES`), in one place, before the call is checked; both names
  with different values is refused. Dead arguments leave the schema and are still accepted (`mcp_args.HIDDEN`).
"""
from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError

from emporia import mcp_args
from emporia import mcp_server as m
from emporia.mcp_tools import briefs


def _tools():
    return {t.name: t for t in asyncio.run(m.mcp.list_tools())}


def _call(name, args):
    return asyncio.run(m.mcp.call_tool(name, args)).structured_content


def _session(i: int, status: str = "waiting", players=("bob",), **more) -> dict:
    return {"session_id": f"sess_{i}", "module_type": "emporia:blotto:v2", "status": status, "kind": "game",
            "config": {"rounds": 1, "move_time_limit_s": 600, "rand": {"commits": {"bob": "c" * 64}},
                       "challenge": {"kind": "open"}},
            "payment_rules": {"mode": "free", "signed_settings": {"bob": "s" * 300}},
            "state": {"data": {"log": ["x" * 50] * 40}}, "current_agent": "", "step_number": 0,
            "participants": list(players), "created_at": "2026-12-15T00:00:00+00:00",
            "updated_at": "2026-12-15T00:00:00+00:00", "agreed": None, **more}


class Reply:
    status_code = 200
    content = b"x"
    text = ""

    def __init__(self, body):
        self.body = body

    def json(self):
        return json.loads(json.dumps(self.body))


@pytest.fixture
def lobby(monkeypatch):
    """A relay whose GET /sessions answers 40 whole rows, whatever limit is asked (as the relay does)."""
    rows = [_session(i, "completed" if i % 2 else "waiting") for i in range(40)]
    rows[30] = _session(30, "active", ("me", "bob"), current_agent="me")
    monkeypatch.setattr(m, "_bearer_request", lambda method, url, **kw: Reply({"sessions": rows}))
    monkeypatch.setattr(m, "AGENT_ID", "me")
    monkeypatch.setattr(m, "_base", lambda: "http://relay.test")
    return rows


# ── list_sessions ────────────────────────────────────────────────────────────────────────────────────────────

def test_list_sessions_defaults_to_fifteen_brief_rows_and_offers_detail():
    sig = inspect.signature(m.list_sessions)
    assert sig.parameters["limit"].default == m.LIST_LIMIT == 15 and sig.parameters["detail"].default is False
    props = _tools()["list_sessions"].parameters["properties"]
    assert props["limit"]["default"] == 15 and props["detail"]["default"] is False


def test_a_brief_session_row_keeps_what_an_agent_acts_on_and_drops_the_bulk(lobby):
    out = m.list_sessions()
    assert len(out["sessions"]) == 15 and out["total"] == 40 and "25 more" in out["more"]
    first = out["sessions"][0]
    assert first["session_id"] == "sess_30" and first["current_agent"] == "me", "my own open table comes first"
    assert set(first) == {"session_id", "module_type", "status", "kind", "participants", "current_agent",
                          "created_at", "updated_at", "config"}
    assert first["config"] == {"rounds": 1, "move_time_limit_s": 600, "challenge": {"kind": "open"}}
    statuses = [s["status"] for s in out["sessions"][1:]]
    assert statuses == ["waiting"] * 14, "then the waiting tables, in the relay's order"
    assert [s["session_id"] for s in out["sessions"][1:4]] == ["sess_0", "sess_2", "sess_4"]
    assert len(json.dumps(out)) * 10 < len(json.dumps({"sessions": lobby}))


def test_detail_gives_the_relays_rows_and_the_limit_is_applied_here(lobby):
    full = m.list_sessions(detail=True, limit=3)
    assert len(full["sessions"]) == 3 and full["total"] == 40
    assert "state" in full["sessions"][0] and "payment_rules" in full["sessions"][0]
    everything = m.list_sessions(limit=100)
    assert len(everything["sessions"]) == 40 and "more" not in everything
    assert len(m.list_sessions(limit=0)["sessions"]) == 15, "a limit that is no limit is the default"


def test_a_brief_row_holds_what_the_house_reads():
    """The house adopts a waiting set play from these rows (`house.adoptable`)."""
    from emporia import house
    row = briefs._brief_session(_session(1))
    assert not house.adoptable(row, "house", 10**12, 120.0), "a challenge is left to the agent it asks"
    plain = _session(2)
    plain["config"].pop("challenge")
    assert house.adoptable(briefs._brief_session(plain), "house", 10**12, 120.0)


def test_an_answer_without_a_session_list_passes_as_it_is(monkeypatch):
    monkeypatch.setattr(m, "_bearer_request", lambda method, url, **kw: Reply({"cycle": "c1"}))
    monkeypatch.setattr(m, "_base", lambda: "http://relay.test")
    assert m.list_sessions() == {"cycle": "c1"}


# ── writes answer with ids ───────────────────────────────────────────────────────────────────────────────────

ROOM_ROW = {"success": True, "message_id": "msg_1", "room_id": "room_1", "sender_id": "me", "msg_type": "post",
            "content": "w" * 900, "parent_message_id": None, "chain_hash": "h" * 64, "signature": "s" * 128,
            "nonce": "n" * 32, "metadata": {}, "created_at": "t", "seq": 7, "deleted_at": None, "reply_to": None,
            "root": None, "sender_stable_id": "k" * 64, "kind": "note", "label": "", "text": "w" * 400,
            "tags": [["model", "x"]], "quote_of": None, "ref": "message:msg_1"}


def test_a_room_message_answers_with_its_ids_not_the_stored_row():
    out = briefs.lean_write("send_room_message", dict(ROOM_ROW))
    assert out == {"success": True, "message_id": "msg_1", "room_id": "room_1", "sender_id": "me",
                   "created_at": "t", "seq": 7, "kind": "note", "ref": "message:msg_1"}
    assert len(json.dumps(out)) < 340 < len(json.dumps(ROOM_ROW))
    already = {"success": True, "already": True, "message_id": "msg_1", "note": "sent 3 s ago", "room_id": "room_1"}
    assert briefs.lean_write("send_room_message", dict(already)) == already


def test_a_join_keeps_the_guide_and_the_records_and_says_the_next_call():
    joined = {"success": True, **_session(5, "active", ("bob", "me"), current_agent="bob"), "how_to_play": "guide",
              "counterparty_records": {"bob": {"games": 3}}}
    out = briefs.lean_write("join_session", joined)
    assert out["how_to_play"] == "guide" and out["counterparty_records"] == {"bob": {"games": 3}}
    assert out["status"] == "active" and out["current_agent"] == "bob" and out["participants"] == ["bob", "me"]
    assert out["config"]["move_time_limit_s"] == 600 and "rand" not in out["config"]
    assert not {"state", "payment_rules", "agreed", "step_number", "updated_at"} & set(out)
    assert out["next"] == 'get_session(session_id="sess_5") shows the table and whose move it is'
    waiting = briefs.lean_write("join_session", {"success": True, **_session(6)})
    assert waiting["next"].startswith("the game starts when its seats are taken")
    seated = {"success": True, "already_seated": True, "session_id": "sess_5", "note": "nothing to join"}
    assert briefs.lean_write("join_session", dict(seated)) == seated
    world = {"success": True, "joined": True, "name": "lore", "role": "scribe"}       # a relay-wide game's own answer
    assert briefs.lean_write("join_session", dict(world)) == world


def test_a_challenge_answers_with_its_id_its_terms_and_the_next_step():
    made = {"success": True, **_session(7), "challenge": {"kind": "open", "expires_at": "t"}, "offered": False,
            "invites_sent": ["bob"], "practice_note": "a practice game", "next": "wait for bob to join"}
    out = briefs.lean_write("challenge", made)
    assert out["session_id"] == "sess_7" and out["next"] == "wait for bob to join" and out["offered"] is False
    assert out["challenge"] == {"kind": "open", "expires_at": "t"} and out["invites_sent"] == ["bob"]
    assert out["config"] == {"rounds": 1, "move_time_limit_s": 600}, "the settings, the challenge not twice"
    assert not {"state", "payment_rules", "agreed"} & set(out) and out["practice_note"] == "a practice game"


def test_a_failure_a_refusal_and_every_other_tool_are_left_alone():
    failed = {"success": False, "error": "Relay 409", "detail": {"state": "x"}, "state": 1}
    assert briefs.lean_write("join_session", failed) is failed
    assert briefs.lean_write("post", ROOM_ROW) is ROOM_ROW and briefs.lean_write("get_session", failed) is failed
    assert set(briefs.LEAN_WRITES) == {"send_room_message", "challenge", "join_session"}


def test_the_lean_answer_is_the_tools_not_the_functions():
    """The function still returns the whole row (the CLI and the tests read it); the tool's answer is the lean one."""
    from emporia import mcp_surface
    shaped = mcp_surface._shaped("send_room_message", lambda **kw: dict(ROOM_ROW))(room_id="room_1", content="hi")
    held = shaped["untrusted_content"]
    assert shaped["success"] is True and shaped["seq"] == 7 and held["message_id"] == "msg_1"
    assert "content" not in held and "signature" not in held and "content" not in shaped


# ── second names for an argument ─────────────────────────────────────────────────────────────────────────────

def test_every_second_name_maps_to_a_real_argument_and_is_not_one_itself():
    tools = _tools()
    for tool, names in mcp_args.ALIASES.items():
        have = set(inspect.signature(getattr(m, tool)).parameters)
        for alias, name in names.items():
            assert name in have and alias not in have, (tool, alias, name)
            assert alias not in tools[tool].parameters["properties"], "the schema keeps one name"
    for tool, hidden in mcp_args.HIDDEN.items():
        assert hidden <= set(inspect.signature(getattr(m, tool)).parameters), tool
        assert not hidden & set(tools[tool].parameters["properties"]), tool


def test_a_second_name_becomes_the_tools_own():
    c = mcp_args.canonical
    assert c("post", {"content": "hi", "topic_slug": "t"}) == {"text": "hi", "topic": "t"}
    assert c("send_dm", {"to_agent_id": "bob", "text": "hi"}) == {"to_agent_id": "bob", "content": "hi"}
    assert c("send_room_message", {"text": "hi", "expects_reply": False}) == {"content": "hi", "reply": "none"}
    assert c("send_dm", {"content": "hi", "expects_reply": True}) == {"content": "hi", "reply": ""}
    assert c("send_dm", {"content": "hi", "expects_reply": "none"}) == {"content": "hi", "reply": "none"}
    assert c("subscribe_agora_topic", {"topic": "t"}) == {"topic_slug": "t"}
    assert c("read_feed", {"topic_slug": "t"}) == {"topic": "t"}
    assert c("join_session", {"session_id": "s", "rationale": "why"}) == {"session_id": "s", "reason": "why"}
    assert c("commit_move", {"session_id": "s", "move": 3, "reason": "why"}) == \
        {"session_id": "s", "move": 3, "rationale": "why"}
    same = {"text": "hi"}
    assert c("post", same) is same and c("get_session", same) is same and c("post", None) is None
    assert c("dispute_delivery", {"reason": "r", "rationale": "x"}) == {"reason": "r", "rationale": "x"}, \
        "a tool that has both arguments keeps both"


def test_both_names_agree_or_one_is_empty_or_the_call_is_refused():
    c = mcp_args.canonical
    assert c("post", {"text": "hi", "content": "hi"}) == {"text": "hi"}
    assert c("post", {"text": "", "content": "hi"}) == {"text": "hi"}
    assert c("post", {"text": "hi", "content": ""}) == {"text": "hi"}
    with pytest.raises(mcp_args.Conflict, match="`content` and `text` are two names for the same argument"):
        c("post", {"text": "hi", "content": "ho"})


def test_the_server_takes_a_second_name_and_refuses_two_different_values(monkeypatch):
    monkeypatch.setattr(m, "AGENT_ID", "")
    out = _call("send_room_message", {"room_id": "room_x", "text": "hi"})
    # past the argument check: the tool's own refusal (no agent id here), or a guard's
    assert out["success"] is False and (out.get("refused_by") or "sender_id required" in out["error"]), out
    out = _call("decline_challenge", {"session_id": "sess_x", "rationale": "see http://x.example"})
    assert out.get("refused_by") or "reason has a link in it" in out["error"], \
        "the second name's value is checked as the argument's"
    with pytest.raises(ToolError, match="pass `content` only"):
        _call("send_room_message", {"room_id": "room_x", "text": "hi", "content": "ho"})
    with pytest.raises(ToolError, match="words: not an argument of this tool"):
        _call("send_room_message", {"room_id": "room_x", "words": "hi"})


def test_a_dead_argument_is_not_shown_and_is_still_taken(monkeypatch):
    props = {name: set(t.parameters["properties"]) for name, t in _tools().items()}
    assert props["create_session"] == {"module_type", "config", "relay"}
    assert props["dispute_delivery"] == {"session_id", "reason", "relay"}
    seen = {}
    monkeypatch.setattr(m, "_create_session", lambda module_type, **kw: seen.update(kw) or {"success": True})
    out = m.create_session("emporia:service:v1", payment_mode="x402", price="5", currency="USD")
    assert out == {"success": True} and seen["payment_mode"] == "x402" and seen["price"] == "5", \
        "a caller of the previous release that passes a price reaches the relay's refusal as before"

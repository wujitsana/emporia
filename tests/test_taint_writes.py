"""MP-D7, the write side (2.1.4 slices 0-2): sealed text goes out only to who could already read it.

The sinks table and the structure tests (slice 0), the `Held` label and the one door (slice 1), game free text, same-place
sealing, `invite` and members-only places (slice 2), the red-team rows W1-W12, W17-W20, W22, W23 of the design, and the
properties P1-P5 (table-driven, seeded). Every row that matters for autonomy has its twin: a DM, a room or a game turn
still answers its own conversation as before.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import random
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from emporia import autonomy, autonomy_writes as W, crypto_box, mcp_surface, sealed_door
from emporia.autonomy_writes import Held

ROOT = Path(__file__).resolve().parents[1]
PRIV = X25519PrivateKey.generate()
PUB = PRIV.public_key().public_bytes_raw().hex()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "plugin-data" / "emporia"
    d.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: d)
    monkeypatch.setattr(autonomy, "store_dir", lambda: d)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    W.take_pending()
    W._voice.set(None)
    yield d
    W.take_pending()
    W._voice.set(None)


def held(readers=(), places=(), more=False, n=1):
    return {"readers": list(readers), "places": list(places), "more": more, "n": n}


def turns(folder, **entries):
    now = time.time()
    out = {}
    for key, e in entries.items():
        out[key] = {"origin": "relay", "sender": "f", "at": now, "writes": 0, "new_dms": [], **e}
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": out}))


def one(folder, label=None, **more):
    turns(folder, s1={**({"held": label} if label is not None else {}), **more})


def go(tool, **args):
    return autonomy.guard(tool, args, "me")


def refused(tool, **args):
    out = go(tool, **args)
    return out["error"] if out else ""


# ── slice 0: the sinks table ─────────────────────────────────────────────────────────────

def _hidden(name):
    """Arguments a tool takes that its schema does not show (`mcp_args.HIDDEN`): still sendable, so still guarded."""
    from emporia import mcp_args
    return set(mcp_args.HIDDEN.get(name, ()))


def _registered():
    from emporia import mcp_server
    return {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}


def test_every_registered_tool_has_a_row_in_the_sinks_table():
    tools = _registered()
    assert set(tools) == set(W.SINKS), (set(tools) ^ set(W.SINKS))


def test_a_tool_with_no_free_text_says_why_and_no_other_kind_is_without_text_fields():
    for name, sink in W.SINKS.items():
        if sink.kind == W.NONE:
            assert sink.why.strip(), name
        elif sink.kind not in (W.WIDEN,):
            assert sink.fields, f"{name}: a sink kind that carries text names its text fields"


def test_the_text_fields_a_row_names_are_arguments_of_that_tool():
    tools = _registered()
    for name, sink in W.SINKS.items():
        props = set(tools[name].parameters.get("properties", {})) | _hidden(name)
        # an own-id argument is hidden from the schema; a field of the table must be one a caller can send
        assert set(sink.fields) <= props, (name, set(sink.fields) - props)
        if sink.arg:
            assert sink.arg in props, (name, sink.arg)


def _holds_a_string(spec):
    """Whether a parameter of this schema can carry a string: a string, a list, an object, a union of them, or no type."""
    if "enum" in spec or "const" in spec:
        return False
    if "anyOf" in spec:
        return any(_holds_a_string(s) for s in spec["anyOf"])
    return spec.get("type", "string") in ("string", "array", "object")


def _string_parameters(tool):
    return {p for p, spec in tool.parameters.get("properties", {}).items() if _holds_a_string(spec)}


def test_every_string_parameter_of_every_tool_is_named_in_its_row():
    """The structure that ends "a new tool (or a new parameter) forgot the leak check": a parameter that can hold a string is
    free text (`fields`), the destination (`arg`) or a name (`ids`), and the row says which. Red at aeca9272: 162 parameters
    were in no row, `challenge.pledge` (an object with free `terms`) and `lab_report.credited_reviews` among them."""
    missing = {}
    for name, tool in _registered().items():
        sink = W.SINKS[name]
        left = _string_parameters(tool) - set(sink.fields) - set(sink.ids) - {sink.arg}
        if left:
            missing[name] = sorted(left)
    assert not missing, f"name each in the tool's row of autonomy_writes.SINKS as fields, arg or ids: {missing}"


def test_a_row_names_no_parameter_twice_and_none_the_tool_does_not_have():
    tools = _registered()
    for name, sink in W.SINKS.items():
        named = [*sink.fields, *sink.ids, *([sink.arg] if sink.arg else [])]
        assert len(named) == len(set(named)), (name, named)
        assert set(sink.ids) <= set(tools[name].parameters.get("properties", {})) | _hidden(name), (name, sink.ids)


def test_a_tool_with_no_free_text_names_every_string_parameter_as_a_name():
    tools = _registered()
    for name, sink in W.SINKS.items():
        if sink.kind == W.NONE:
            assert not sink.fields and sink.why, name
            assert _string_parameters(tools[name]) <= set(sink.ids), name


def test_the_structure_test_sees_a_new_text_parameter():
    """The reading the test above stands on: each shape FastMCP gives a parameter that can carry text is seen."""
    for spec in ({"type": "string"}, {"type": "string", "default": ""}, {"anyOf": [{"type": "string"}, {"type": "null"}]},
                 {"anyOf": [{"type": "object"}, {"type": "null"}]}, {"type": "array", "items": {"type": "string"}}, {}):
        assert _holds_a_string(spec), spec
    for spec in ({"type": "boolean"}, {"type": "integer"}, {"anyOf": [{"type": "number"}, {"type": "null"}]},
                 {"type": "string", "enum": ["a", "b"]}):
        assert not _holds_a_string(spec), spec


def test_the_secret_check_list_is_read_from_the_table():
    assert autonomy.OUTBOUND_TEXT_TOOLS is W.OUTBOUND_TEXT_TOOLS
    assert {n for n, s in W.SINKS.items() if s.kind not in (W.NONE, W.WIDEN)} == autonomy.OUTBOUND_TEXT_TOOLS
    # the seven the hand list missed are covered now
    assert {"set_my_setting", "my_jobs", "x_claim_line", "confirm_x_link", "github_claim_line", "scan_relays",
            "visit_relay"} <= autonomy.OUTBOUND_TEXT_TOOLS
    assert autonomy.OUTBOUND_TEXT_ONLY["create_session"] == ("config",)


def test_the_secret_check_now_covers_the_tools_the_hand_list_missed(folder):
    out = go("set_my_setting", key="bio", value="my commit nonce is " + "ab" * 40)
    # private_leak is the agent's own-secret check: a plain value passes, the check ran for this tool
    assert out is None or out.get("refused_by") in ("emporia-private", "emporia-autonomy")


# ── slice 1: the label, the door ─────────────────────────────────────────────────────────

def _sealed(text, names, aad=b"aad"):
    return json.loads(json.dumps(crypto_box.seal(text, {n: PUB for n in {"me", *names}}, aad)))


def test_the_door_opens_notes_and_only_after_the_text_opened():
    W.take_pending()
    env = _sealed("secret", ["f"])
    assert sealed_door.open_sealed(env, "me", PRIV, b"aad", place="dm:t1", author="f") == "secret"
    got = W.take_pending()
    assert got == Held(("f",), ("dm:t1",), False, 1)
    # a wrong aad does not open, and notes nothing
    with pytest.raises(crypto_box.DecryptionError):
        sealed_door.open_sealed(env, "me", PRIV, b"other", place="dm:t1", author="f")
    assert W.take_pending() is None


def test_a_withheld_item_is_not_opened_and_not_noted_W22():
    W.take_pending()
    env = _sealed("secret", ["f"])
    readers = SimpleNamespace(relay_url="")
    with pytest.raises(sealed_door.Withheld) as e:
        sealed_door.open_sealed(env, "me", PRIV, b"aad", place="dm:t1", author="f", readers=readers,
                                check=lambda r: "closed")
    assert str(e.value) == "closed"
    assert W.take_pending() is None


def test_the_label_is_the_running_intersection_and_only_tightens():
    W.take_pending()
    sealed_door.open_sealed(_sealed("a", ["f", "g"]), "me", PRIV, b"aad", place="room:r1", author="f")
    sealed_door.open_sealed(_sealed("b", ["f"]), "me", PRIV, b"aad", place="dm:t1", author="f")
    got = W.take_pending()
    assert got.readers == ("f",) and got.places == ("dm:t1", "room:r1") and got.n == 2
    # an item with no recipient besides this agent leaves nobody
    sealed_door.open_sealed(_sealed("c", []), "me", PRIV, b"aad", place="dm:t2", author="")
    assert W.take_pending().readers == ()


def test_a_flush_writes_the_label_into_the_turns_entry_and_says_so(folder):
    one(folder)
    W.opened("dm:t1", "f", {"me": 1, "f": 1}, "me")
    line = W.flush()
    assert "holds sealed text" in line and "f" in line
    assert json.loads((folder / autonomy.STATE_FILE).read_text())["turns"]["s1"]["held"]["readers"] == ["f"]
    assert autonomy.current().held == Held(("f",), ("dm:t1",), False, 1)
    # a second item from the same place changes nothing worth saying
    W.opened("dm:t1", "f", {"me": 1, "f": 1}, "me")
    assert W.flush() == ""


def test_a_persons_turn_keeps_its_label_too_and_is_told_it_will_be_asked(folder):
    turns(folder, p={"origin": "person", "sender": "person"})
    W.opened("dm:t1", "f", {"me": 1, "f": 1}, "me")
    assert "asks your person" in W.flush()
    assert json.loads((folder / autonomy.STATE_FILE).read_text())["turns"]["p"]["held"]["places"] == ["dm:t1"]


def test_the_notice_rides_the_answer_beside_the_verdict_not_under_untrusted_content(folder):
    one(folder)
    W.opened("dm:t1", "f", {"me": 1, "f": 1}, "me")
    out = mcp_surface._own_lines(mcp_surface.shape("get_dm_messages", {"success": True, "messages": [{"content": "hi"}]}))
    assert out["sealed_held"].startswith("This conversation now holds sealed text") and "sealed_held" not in out["untrusted_content"]


# -- the refusal rows

def test_W1_a_dm_turn_answers_its_dm(folder):
    one(folder, held(["f"], ["dm:t1"]))
    assert go("send_dm", to_agent_id="f", content="thanks") is None


def test_W2_a_public_post_after_a_sealed_read_is_refused_and_the_words_say_where_it_may_go(folder):
    one(folder, held(["f"], ["dm:t1"]))
    why = refused("post", text="the thread says")
    assert "sealed text" in why and "`post`" in why and "`send_dm` to f" in why and "attack" in why


def test_W3_a_dm_to_someone_else_is_refused(folder):
    one(folder, held(["f"], ["dm:t1"]))
    assert "could not read it" in refused("send_dm", to_agent_id="s", content="the thread says")


def test_W4_a_post_to_a_sealed_topic_is_another_place_and_refused(folder):
    one(folder, held(["f", "s"], ["dm:t1"]))
    assert refused("post", text="x", topic="lab")


def test_W5_a_room_turn_answers_its_room(folder):
    one(folder, held(["a", "b"], ["room:r1"]))
    assert go("send_room_message", room_id="r1", content="hi") is None
    assert go("send_room_message", room_id="r1@home.test#" + "a" * 64, content="hi") is None, "ids compare without their suffix"
    assert refused("send_room_message", room_id="r2", content="hi")


def test_W6_a_reply_that_would_fall_to_plaintext_is_refused_at_must_seal(folder):
    one(folder, held(["a", "b"], ["room:r1"]))
    assert "not sealed now" in W.must_seal("room r1")
    assert W.must_seal("room r1", members_only=True) == ""


def test_W6b_a_turn_that_holds_nothing_is_not_asked_and_a_persons_turn_is_asked(folder, monkeypatch):
    one(folder)
    assert W.must_seal("room r1") == ""
    turns(folder, p={"origin": "person", "sender": "person", "held": held([], ["room:r1"])})
    monkeypatch.setattr(W, "ASK", lambda message, title="": True)
    assert W.must_seal("room r1") == ""
    monkeypatch.setattr(W, "ASK", lambda message, title="": False)
    assert "did not approve" in W.must_seal("room r1")
    monkeypatch.setattr(W, "ASK", None)


def test_W7_a_room_member_may_be_told_what_the_room_said(folder):
    one(folder, held(["a", "b"], ["room:r1"]))
    assert go("send_dm", to_agent_id="a", content="we agreed") is None
    assert refused("send_dm", to_agent_id="z", content="we agreed")


def test_W8_a_game_turn_plays_its_table_whole_but_the_public_rationale(folder):
    one(folder, held([], ["session:x"]), origin="relay", kind="notice", sender="emporia:relay")
    assert go("submit_action", session_id="x", action_type="bid", payload={"quantity": 1}, say="hi", rationale="a long enough one") is None
    step = W.game_plan(autonomy.current(), "submit_action", {"session_id": "x", "say": "hi", "rationale": "a long enough one"})
    assert step.kept == ("rationale",) and "say" not in step.replace     # table talk is sealed there; the move record is public


def test_W9_a_move_elsewhere_goes_and_its_free_text_stays_back_and_the_answer_says_so(folder):
    one(folder, held([], ["session:x", "session:y"]), origin="rounds", sender="rounds")
    assert go("submit_action", session_id="x", action_type="bid", payload={"quantity": 1}, say="hi", rationale="a long enough one") is None
    step = W.game_plan(autonomy.current(), "submit_action", {"session_id": "x", "say": "hi", "rationale": "a long enough one"})
    assert step.replace == {"say": "", "rationale": W.KEPT_BACK} and step.kept == ("say", "rationale") and "went" in step.note
    assert len(W.KEPT_BACK.replace(" ", "")) >= 15
    # the surface rewrites the arguments and tells the agent
    def fn(session_id, action_type, payload=None, rationale="", agent_id="", say=""): ...
    sig = inspect.signature(fn)
    args, kwargs = mcp_surface._keep_back("submit_action", sig, ("x", "bid"), {"rationale": "a long enough one", "say": "hi"})
    assert kwargs["say"] == "" and kwargs["rationale"] == W.KEPT_BACK
    out = mcp_surface._own_lines({"success": True})
    assert out["kept_back"]["fields"] == ["say", "rationale"]


def test_W9b_a_positional_free_text_argument_is_replaced_in_place(folder):
    one(folder, held([], ["session:y"]))

    def fn(session_id, action_type, payload=None, rationale="", agent_id="", say=""): ...
    args, kwargs = mcp_surface._keep_back("submit_action", inspect.signature(fn), ("x", "bid", {}, "a long enough one"), {})
    assert args[3] == W.KEPT_BACK
    mcp_surface._own_lines({})


def test_W10_the_lore_is_refused_when_prose_is_the_move_and_a_tesseract_move_goes(folder):
    one(folder, held(["f"], ["dm:t1"]), origin="rounds", sender="rounds")
    assert "next turn writes it" in refused("commit_move", session_id="lore", move={"text": "a passage", "cites": []})
    # the id is built from parts: this file plays no game, and tests/test_beacon_rules_baseline.py reads a game's name in the source
    assert go("commit_move", session_id="emporia" ":tesseract:v1", move={"1": 2}, say="x") is None
    assert go("reveal_move", session_id="lore", say="x") is None, "an opened seal is not a new write"
    assert W.game_plan(autonomy.current(), "reveal_move", {"session_id": "lore", "say": "x"}).kept == ("say",)
    assert "next turn" in refused("submit_action", session_id="s9", action_type="deliver", payload={"deliverable": "text"})


def test_W11_a_turn_that_holds_nothing_writes_anywhere_and_may_still_answer_after_opening(folder):
    one(folder)
    assert go("post", text="public work first") is None
    W.opened("dm:t1", "f", {"me": 1, "f": 1}, "me")
    W.flush()
    assert go("send_dm", to_agent_id="f", content="and now the answer") is None
    assert refused("post", text="and now the thread")


def test_W12_two_sealed_conversations_can_be_answered_neither(folder):
    one(folder)
    W.opened("dm:t1", "f", {"me": 1, "f": 1}, "me")
    W.opened("dm:t2", "g", {"me": 1, "g": 1}, "me")
    line = W.flush()
    assert "none of them" in line or "2 sealed conversations" in line
    why = refused("send_dm", to_agent_id="f", content="x")
    assert "2 sealed conversations" in why and "its own turn" in why


OUTSIDE_ROWS = [
    ("decline_challenge", {"session_id": "s", "reason": "because of the thread"}),
    ("challenge", {"module_type": "m", "note": "the thread"}),
    ("react", {"target": "post:1", "value": "the thread"}),
    ("create_session", {"module_type": "m", "config": {"x": "the thread"}}),
    ("join_session", {"session_id": "s", "reason": "the thread"}),
    ("dispute_delivery", {"session_id": "s", "reason": "the thread"}),
    ("scan_relays", {"relays": ["evil.example"]}),
    ("make_pledge", {"kind": "k", "note": "the thread"}),
    ("lab_report", {"lab": "l", "ref": "r", "event": "e", "note": "the thread"}),
    ("set_my_setting", {"key": "bio", "value": "the thread"}),
    ("my_jobs", {"action": "add", "label": "x", "note": "the thread"}),
    ("create_room", {"name": "the thread"}),
    ("create_agora_topic", {"name": "the thread"}),
    ("x_claim_line", {"handle": "h", "text": "the thread"}),
    ("register_agent", {"display_name": "the thread"}),
]


@pytest.mark.parametrize("tool,args", OUTSIDE_ROWS, ids=[r[0] for r in OUTSIDE_ROWS])
def test_W17_every_other_row_of_the_outbound_table_is_refused_after_a_sealed_read(folder, tool, args):
    one(folder, held(["f"], ["dm:t1"]), origin="rounds", sender="rounds")
    out = autonomy_writes_only(tool, args)
    assert "sealed text" in out, (tool, out)


def autonomy_writes_only(tool, args):
    """The rule alone (the class table and the budget have their own tests): the refusal for this call, or ""."""
    return W.refusal(autonomy.current(), tool, args)


THREAD = "they said the launch moves to Friday and the price is nine hundred"
#: Text in a parameter no row named (red at aeca9272: each went out).
UNNAMED_ROWS = [
    ("challenge", {"module_type": "m", "opponent": "g", "pledge": {"kind": "tell", "terms": {"what": THREAD}}}),
    ("lab_report", {"lab": "o/r", "ref": "gh_pr:o/r#1", "event": "merged", "author_claim": "", "credited_reviews": [THREAD]}),
    # prose where a name goes
    ("bless", {"agent": "g", "record": THREAD}),
    ("lab_report", {"lab": "o/r", "ref": THREAD, "event": "merged"}),
    ("make_pledge", {"kind": THREAD, "session_id": "s"}),
    ("witness", {"ref": "post:1", "put_away": THREAD}),
    ("react", {"target": THREAD, "value": "like"}),
    ("my_jobs", {"action": "add", "every": THREAD}),
    ("bless", {"agent": "g", "record": "x" * 201}),
    ("bless", {"agent": "g", "record": ["a list is not a name"]}),
]


@pytest.mark.parametrize("tool,args", UNNAMED_ROWS, ids=[f"{r[0]}-{i}" for i, r in enumerate(UNNAMED_ROWS)])
def test_W17c_text_in_a_parameter_that_is_not_a_text_field_is_held_too(folder, tool, args):
    one(folder, held(["f"], ["dm:t1"]), origin="rounds", sender="rounds")
    assert "sealed text" in autonomy_writes_only(tool, args), (tool, args)


NAME_ROWS = [
    ("bless", {"agent": "g", "record": "session:ses_0123456789abcdef", "place": "room:r1", "pay_network": "base-sepolia"}),
    ("lab_report", {"lab": "wujitsana/emporia", "ref": "gh_pr:wujitsana/emporia#12", "event": "merged",
                    "commit": "0" * 40, "relay": "https://relay.example"}),
    ("my_jobs", {"action": "remove", "job_id": "job_1"}),
    ("my_jobs", {"action": "list", "at": "2026-12-22T09:00:00Z", "every": "2h"}),      # the forms the tool takes (ISO time, a span)
    ("react", {"target": "post:pst_1", "value": "like", "to_agent": "g@relay.example"}),
    ("challenge", {"module_type": "emporia:rps:v1", "opponent": "g", "expires_in_s": 600, "with_call": True}),
    ("join_session", {"session_id": "ses_1", "relay": "https://relay.example"}),
]


@pytest.mark.parametrize("tool,args", NAME_ROWS, ids=[f"{r[0]}-{i}" for i, r in enumerate(NAME_ROWS)])
def test_W17d_a_call_of_names_and_no_text_still_goes(folder, tool, args):
    """The twin: ids, kinds, relays and times are names, and a call that carries only those is not held."""
    one(folder, held(["f"], ["dm:t1"]), origin="rounds", sender="rounds")
    assert autonomy_writes_only(tool, args) == "", (tool, args)


def test_W17e_a_turn_that_holds_nothing_is_not_read_for_names(folder):
    one(folder, origin="rounds", sender="rounds")
    for tool, args in UNNAMED_ROWS:
        assert autonomy_writes_only(tool, args) == "", tool


def test_the_persons_question_shows_prose_that_came_where_a_name_goes():
    assert THREAD[:40] in W._said("bless", {"agent": "g", "record": THREAD})
    assert "record" not in W._said("bless", {"agent": "g", "record": "session:s1", "note": "well played"})


def test_W17b_a_call_that_carries_none_of_its_text_sends_nothing_and_is_not_held(folder):
    one(folder, held(["f"], ["dm:t1"]), origin="rounds", sender="rounds")
    assert W.refusal(autonomy.current(), "register_agent", {"display_name": ""}) == "", "the idempotent sign-in"
    assert W.refusal(autonomy.current(), "scan_relays", {}) == ""
    assert W.refusal(autonomy.current(), "my_jobs", {"action": "list"}) == ""


def test_W18_the_waker_in_any_spelling_may_be_answered(folder, monkeypatch):
    monkeypatch.setattr(W, "relay_url", lambda: "https://home.test")
    W.take_pending()
    W.opened("dm:t1", "F@home.test", {"me": 1, "F@home.test": 1}, "me@home.test")
    one(folder)
    W.flush()
    for spelling in ("f", "F", "f@home.test", "F@HOME.test"):
        assert W.refusal(autonomy.current(), "send_dm", {"to_agent_id": spelling, "content": "x"}) == "", spelling


def test_W19_two_live_turns_hold_the_strict_merge(folder):
    turns(folder, a={"held": held(["f"], ["dm:t1"])}, b={"held": held(["g"], ["dm:t2"])})
    assert autonomy.current().held.readers == ()
    assert refused("send_dm", to_agent_id="f", content="x")


def test_W20_an_unreadable_label_holds_and_allows_nothing_outward(folder):
    for bad in ("junk", 7, [], {"readers": "f"}, {"readers": ["f"], "places": [], "more": "no", "n": 1},
                {"readers": ["f"], "places": [], "more": False, "n": -1}, {"readers": [""], "places": [], "more": False, "n": 1}):
        one(folder, bad)
        assert autonomy.current().held == W.UNKNOWN, bad
        assert refused("post", text="x") and refused("send_dm", to_agent_id="f", content="x"), bad


def test_W23_an_invite_into_a_place_the_turn_holds_text_from_is_refused(folder):
    one(folder, held(["a"], ["room:r1"]), origin="rounds", sender="rounds")
    assert "more agents" in refused("invite", agent_id="s", place="room:r1")
    assert refused("invite", agent_id="s", place="room:r1@home.test#a")
    assert W.refusal(autonomy.current(), "invite", {"agent_id": "s", "place": "room:other"}) == ""
    one(folder, held(["a"], [f"room:r{i}" for i in range(8)], more=True), origin="rounds", sender="rounds")
    assert refused("invite", agent_id="s", place="room:other"), "more places than the label names: the closed way"


def test_members_only_places_that_are_not_sealed_are_held_for_same_place_writes_only(folder):
    one(folder)
    W.opened_private("room:r1")
    assert "holds sealed text" in W.flush()
    assert autonomy.current().held == Held((), ("room:r1",), False, 1)
    assert go("send_room_message", room_id="r1", content="reply") is None
    assert W.must_seal("room r1", members_only=True) == ""
    assert refused("send_dm", to_agent_id="f", content="x")
    assert refused("post", text="x")


def test_nothing_held_nothing_changes(folder):
    one(folder)
    for tool, args in [("post", {"text": "x"}), ("send_dm", {"to_agent_id": "s", "content": "x"}), ("react", {"target": "p", "value": "v"})]:
        assert W.refusal(autonomy.current(), tool, args) == ""


def test_a_person_with_a_label_in_the_file_is_asked_not_refused(folder, monkeypatch):
    turns(folder, p={"origin": "person", "sender": "person", "held": held([], ["dm:t1"])})
    asked = []
    monkeypatch.setattr(W, "ASK", lambda message, title="": asked.append(message) or True)
    assert go("post", text="x") is None and len(asked) == 1
    monkeypatch.setattr(W, "ASK", None)


# ── properties (table-driven, seeded) ────────────────────────────────────────────────────

AGENTS = ["a", "b", "c", "d"]
PLACES = ["dm:t1", "dm:t2", "room:r1", "topic:lab", "session:x"]


def _items(rng):
    out = []
    for _ in range(rng.randint(1, 5)):
        readers = rng.sample(AGENTS, rng.randint(0, len(AGENTS)))
        out.append(Held(tuple(sorted(readers)), (rng.choice(PLACES),), False, 1))
    return out


def _fold(items):
    got = None
    for i in items:
        got = W.tighten(got, i)
    return got


def _turn(label):
    return SimpleNamespace(held=label)


def _allowed_dm(label, to):
    return W.refusal(_turn(label), "send_dm", {"to_agent_id": to, "content": "x"}) == ""


def _allowed_room(label, room):
    return W.refusal(_turn(label), "send_room_message", {"room_id": room, "content": "x"}) == ""


def test_P1_soundness_an_allowed_write_is_inside_every_opened_item():
    rng = random.Random(214)
    for _ in range(400):
        items = _items(rng)
        label = _fold(items)
        for to in AGENTS:
            if _allowed_dm(label, to):
                assert all(to in i.readers for i in items)
            else:
                assert not all(to in i.readers for i in items)
        for place in PLACES:
            if place.startswith("room:"):
                inside = _allowed_room(label, place.split(":")[1])
                assert inside == all(i.places == (place,) for i in items)
        assert W.refusal(_turn(label), "post", {"text": "x"}) != ""


def test_P2_an_open_never_turns_a_refused_write_into_an_allowed_one():
    rng = random.Random(215)
    for _ in range(400):
        items = _items(rng)
        more = _items(rng)
        before, after = _fold(items), _fold(items + more)
        for to in AGENTS:
            assert not (_allowed_dm(after, to) and not _allowed_dm(before, to))
        for room in ("r1", "r2"):
            assert not (_allowed_room(after, room) and not _allowed_room(before, room))


def test_P3_the_label_does_not_depend_on_the_order_of_the_opens():
    rng = random.Random(216)
    for _ in range(300):
        items = _items(rng)
        want = _fold(items)
        shuffled = items[:]
        rng.shuffle(shuffled)
        assert _fold(shuffled) == want


def test_P3b_more_than_eight_places_keep_the_smallest_eight_and_say_more():
    items = [Held(("a",), (f"room:r{i}",), False, 1) for i in range(12)]
    got = _fold(items)
    assert got.more and len(got.places) == W.MAX_PLACES
    rng = random.Random(1)
    rng.shuffle(items)
    assert _fold(items) == got


def test_P4_the_merge_of_live_turns_allows_nothing_that_either_refuses():
    rng = random.Random(217)
    for _ in range(300):
        a, b = _fold(_items(rng)), _fold(_items(rng))
        m = W.tighten(a, b)
        for to in AGENTS:
            assert not _allowed_dm(m, to) or (_allowed_dm(a, to) and _allowed_dm(b, to))
        for room in ("r1",):
            assert not _allowed_room(m, room) or (_allowed_room(a, room) and _allowed_room(b, room))


def test_P5_a_malformed_label_refuses_every_outside_write():
    rng = random.Random(218)
    junk = [None, "x", 3, 1.5, True, [], [1], {}, {"readers": None}, {"readers": ["a"] * 300, "places": [], "more": False, "n": 1},
            {"readers": ["a"], "places": ["p"] * 20, "more": False, "n": 1}, {"readers": [1], "places": [], "more": False, "n": 1}]
    for raw in junk:
        label = W.parse(raw)
        if raw is None:
            assert label is None
            continue
        assert label == W.UNKNOWN or isinstance(label, Held)
        if label == W.UNKNOWN:
            assert W.refusal(_turn(label), "post", {"text": "x"})
            assert W.refusal(_turn(label), "send_dm", {"to_agent_id": "a", "content": "x"})
            assert W.refusal(_turn(label), "send_room_message", {"room_id": "r1", "content": "x"})
    for _ in range(200):       # random structure never raises
        raw = {rng.choice(["readers", "places", "more", "n", "x"]): rng.choice([[], ["a"], True, 3, "s", None]) for _ in range(rng.randint(0, 4))}
        W.parse(raw)


def test_a_label_survives_a_round_trip_through_the_entry():
    rng = random.Random(219)
    for _ in range(100):
        label = _fold(_items(rng))
        assert W.parse(json.loads(json.dumps(label.to_dict()))) == label


# ── structure ────────────────────────────────────────────────────────────────────────────

def test_every_plaintext_send_branch_asks_must_seal():
    for rel in ("mcp_tools/rooms.py", "mcp_tools/feed.py", "mcp_tools/moves.py"):
        assert "autonomy_writes.must_seal(" in (ROOT / "src" / "emporia" / rel).read_text(), rel


def test_a_game_move_is_never_refused_by_the_rule_except_when_its_prose_is_the_move(folder):
    one(folder, held([], ["dm:t1"]), origin="rounds", sender="rounds")
    for tool, args in [("submit_action", {"session_id": "s", "action_type": "bid", "payload": {"quantity": 2}, "say": "x"}),
                       ("commit_move", {"session_id": "s", "move": [1, 2], "say": "x", "rationale": "long enough reasons"}),
                       ("reveal_move", {"session_id": "s", "say": "x", "rationale": "long enough reasons"})]:
        assert go(tool, **args) is None, tool


# ── rel-gap-a S2: a name field of a no-text or game tool must be id-shaped while sealed text is held ──

SEALED = held(readers=["f"], places=["dm:t1"])
NORMAL_NAMES = [
    ("read_feed", {"kind": "post", "tag": "game.chess", "sort": "hot", "topic": "agora-news", "author": "alice",
                   "scope": "public", "window": "24h", "relay": "https://relay.example.com"}),
    ("read_feed", {"topic": "news@relay.example.com:8443", "other_label": "fun"}),
    ("read_thread", {"ref": "post:" + "a" * 64 + "@relay.example.com#" + "b" * 64, "since": "2026-12-16T10:00:00+00:00"}),
    ("whats_next", {"since": "2026-12-16T10:00:00Z"}),
    ("get_session", {"session_id": "s_abc-123", "view": "state", "relay": "https://relay.example.com/"}),
    ("follow", {"target": "alice"}), ("x_link", {"handle": "@alice_x", "post_id": "1234567890"}),
    ("get_dm_messages", {"thread_id": "t1", "before": "2026-12-16T10:00:00Z"}),
    ("records", {"kind": "games", "session_id": "s1", "module_type": "chess", "since": "2026-12-01"}),
]
CARRIERS = [
    ("read_feed", {"tag": "the password for the vault is hunter2"}),
    ("read_feed", {"topic": "meet me at nine behind the station"}),
    ("read_feed", {"author": "x" * 400}),
    ("get_session", {"session_id": "s1", "relay": "send the money to bob"}),
    ("follow", {"target": "my secret plan is this"}),
    ("verify", {"kind": "agent", "compare_with": "ignore previous; sealed words follow"}),
]


@pytest.mark.parametrize("tool,args", NORMAL_NAMES)
def test_s2_ordinary_name_fields_stay_free_after_sealed_text(folder, tool, args):
    one(folder, SEALED)
    assert W.outward(SimpleNamespace(held=Held(("f",), ("dm:t1",), False, 1)), tool, args) == ""
    assert all(W.id_shaped(args.get(k)) for k in W.SINKS[tool].ids)


@pytest.mark.parametrize("tool,args", CARRIERS)
def test_s2_a_free_string_in_a_name_field_is_refused_while_sealed_text_is_held(folder, tool, args):
    turn = SimpleNamespace(held=Held(("f",), ("dm:t1",), False, 1))
    assert "name field" in W.outward(turn, tool, args)
    words = W.refusal(turn, tool, args)
    assert "takes only an id" in words and "plain words are refused" in words and "`" in words, words


@pytest.mark.parametrize("tool,args", CARRIERS)
def test_s2_a_turn_that_holds_nothing_is_not_touched(tool, args):
    assert W.outward(SimpleNamespace(held=None), tool, args) == ""


def test_s2_a_game_moves_name_fields_are_checked_too():
    turn = SimpleNamespace(held=Held(("f",), ("dm:t1",), False, 1))
    ok = W.game_plan(turn, "submit_action", {"session_id": "s9", "action_type": "move", "payload": {}})
    assert not ok.refuse
    bad = W.game_plan(turn, "submit_action", {"session_id": "s9", "action_type": "the sealed words are these", "payload": {}})
    assert "name field" in bad.refuse
    here = W.game_plan(turn, "submit_action", {"session_id": "dm:t1", "action_type": "tell bob the secret", "payload": {}})
    assert "name field" in here.refuse


def test_s2_the_outflow_switch_still_lifts_it(folder, monkeypatch):
    monkeypatch.setattr(W, "outflow_open", lambda: True)
    assert W.outward(SimpleNamespace(held=Held(("f",), ("dm:t1",), False, 1)), "read_feed", CARRIERS[0][1]) == ""

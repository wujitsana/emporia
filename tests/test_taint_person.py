"""MP-D7, the write side, slice 4: the person's own turn.

In the person's own chat, after sealed text was opened in it (or carried into it), each outward write asks the person: an
approve verdict with a plain message saying sealed text was read and what the write would send where. Unattended turns keep
refusing as built. The one switch, `EMPORIA_SEALED_OUTFLOW=open`, turns the rule off. Writes that carry no sealed-derived
text where the design lets them pass (to a reader, into the same place, with no free text) are never asked.

The 40-flow set at the bottom is the false-ask measure: a realistic spread of own-turn flows, each with the number of questions
it must cost.
"""

from __future__ import annotations

import json
import time

import pytest

from emporia import autonomy, autonomy_writes as W, crypto_box, sealed_door  # noqa: F401
from emporia.autonomy_writes import Held


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "plugin-data" / "emporia"
    d.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: d)
    monkeypatch.setattr(autonomy, "store_dir", lambda: d)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.delenv("EMPORIA_SEALED_OUTFLOW", raising=False)
    monkeypatch.setattr(W, "ASK", None)
    W.take_pending()
    W._voice.set(None)
    W._process_held = None
    W._approved.set(False)
    yield d
    W.take_pending()
    W._voice.set(None)
    W._process_held = None
    W._approved.set(False)


class Asker:
    """A stand-in for the person: records each question, answers as told (True, False, or None for a client that cannot ask)."""
    def __init__(self, answer=True):
        self.answer, self.asked = answer, []

    def __call__(self, message, title="Approve"):
        self.asked.append(message)
        return self.answer


def held(readers=(), places=(), more=False, n=1):
    return {"readers": list(readers), "places": list(places), "more": more, "n": n}


def person(folder, label=None, **more):
    entry = {"origin": "person", "sender": "person", "at": time.time(), "writes": 0, "new_dms": [], **more}
    if label is not None:
        entry["held"] = label
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {"p1": entry}}))


def unattended_turn(folder, label=None):
    entry = {"origin": "relay", "sender": "f", "at": time.time(), "writes": 0, "new_dms": []}
    if label is not None:
        entry["held"] = label
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {"s1": entry}}))


def go(tool, **args):
    return autonomy.guard(tool, args, "me")


DM_F = held(["f"], ["dm:t1"])


# ── the person's turn holds the label ────────────────────────────────────────────────────

def test_the_persons_turn_carries_the_label_its_entry_holds(folder):
    person(folder, DM_F)
    turn = autonomy.current()
    assert not turn.autonomous and turn.origin == "person"
    assert turn.held == Held(("f",), ("dm:t1",), False, 1)


def test_the_persons_turn_without_a_label_holds_nothing(folder):
    person(folder)
    assert autonomy.current().held is None


def test_a_sealed_open_in_the_persons_turn_writes_the_label_into_its_entry_and_tells_the_agent(folder, monkeypatch):
    person(folder)
    W.opened("dm:t1", "f", {"me": "x", "f": "y"}, "me")
    W.flush()
    stored = json.loads((folder / autonomy.STATE_FILE).read_text())["turns"]["p1"]
    assert stored["held"]["places"] == ["dm:t1"] and stored["held"]["readers"] == ["f"]
    said = W._voice.get() or {}
    assert "asks your person" in said["sealed_held"]


def test_two_live_person_turns_each_hold_what_either_opened_the_strict_way(folder):
    now = time.time()
    entry = {"origin": "person", "sender": "person", "at": now, "writes": 0, "new_dms": []}
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {"a": entry, "b": {**entry, "held": DM_F}}}))
    assert autonomy.current().held == Held(("f",), ("dm:t1",), False, 1)


def test_a_host_with_no_profile_that_runs_as_the_person_keeps_the_label_in_the_process(folder, monkeypatch):
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "person")
    W.opened("dm:t1", "f", {"me": "x", "f": "y"}, "me")
    W.flush()
    assert autonomy.current().held == Held(("f",), ("dm:t1",), False, 1)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go("post", text="hello") is None and len(ask.asked) == 1


# ── what the person is asked, and what is free ───────────────────────────────────────────

def test_a_public_post_after_sealed_text_asks_and_yes_sends_it(folder, monkeypatch):
    person(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go("post", text="the thread said we ship on friday") is None
    assert len(ask.asked) == 1
    msg = ask.asked[0]
    assert "sealed" in msg and "post" in msg and "the thread said we ship on friday" in msg and "a DM (t1)" in msg


def test_no_refuses_the_write_and_says_so(folder, monkeypatch):
    person(folder, DM_F)
    monkeypatch.setattr(W, "ASK", Asker(False))
    out = go("post", text="x" * 30)
    assert out and out["success"] is False and "did not approve" in out["error"]


def test_a_client_that_cannot_ask_refuses_and_names_the_setting(folder, monkeypatch):
    person(folder, DM_F)
    monkeypatch.setattr(W, "ASK", Asker(None))
    out = go("post", text="hello there everyone")
    assert out and "EMPORIA_SEALED_OUTFLOW" in out["error"]


@pytest.mark.parametrize("tool,args", [
    ("send_dm", {"to_agent_id": "s", "content": "hi"}),
    ("post", {"text": "hello"}),
    ("react", {"target": "post:p1", "value": "idea"}),
    ("challenge", {"opponent": "s", "note": "go"}),
    ("lab_report", {"note": "n"}),
    ("set_my_setting", {"key": "about", "value": "v"}),
    ("create_room", {"name": "a room", "description": "d"}),
    ("visit_relay", {"relay": "https://r.example"}),
])
def test_every_outward_sink_asks_in_the_persons_turn(folder, monkeypatch, tool, args):
    person(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go(tool, **args) is None
    assert len(ask.asked) == 1, tool


def test_a_reply_to_a_reader_is_free(folder, monkeypatch):
    person(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go("send_dm", to_agent_id="f", content="ok, sounds good") is None
    assert ask.asked == []


def test_a_reply_into_the_same_room_is_free(folder, monkeypatch):
    person(folder, held([], ["room:r1"]))
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go("send_room_message", room_id="r1", content="agreed") is None
    assert ask.asked == []
    assert go("send_room_message", room_id="r2", content="agreed") is None
    assert len(ask.asked) == 1


def test_a_write_with_no_free_text_and_a_tool_with_none_are_free(folder, monkeypatch):
    person(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    for tool, args in [("follow", {"agent_id": "s"}), ("read_feed", {}), ("get_dm_messages", {"thread_id": "t1"}),
                       ("post", {"text": ""}), ("agent_card", {"agent": "s"})]:
        assert go(tool, **args) is None, tool
    assert ask.asked == []


def test_a_person_turn_that_holds_nothing_is_never_asked(folder, monkeypatch):
    person(folder)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    for tool, args in [("post", {"text": "hello"}), ("send_dm", {"to_agent_id": "s", "content": "x"}),
                       ("create_room", {"name": "n", "description": "d"})]:
        assert go(tool, **args) is None
    assert ask.asked == []


def test_unattended_turns_keep_refusing_and_never_ask(folder, monkeypatch):
    unattended_turn(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    out = go("post", text="hello")
    assert out and "sealed text" in out["error"] and ask.asked == []


# ── the switch ───────────────────────────────────────────────────────────────────────────

def test_the_switch_turns_the_rule_off_for_every_kind_of_turn(folder, monkeypatch):
    monkeypatch.setenv("EMPORIA_SEALED_OUTFLOW", "open")
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    person(folder, DM_F)
    assert go("post", text="hello") is None
    unattended_turn(folder, DM_F)
    assert go("post", text="hello") is None
    assert W.must_seal("room r1") == ""
    assert W.game_plan(autonomy.current(), "submit_action", {"session_id": "x", "say": "hi", "rationale": "because of this"}).kept == ()
    assert ask.asked == []
    assert W.outflow_open()


@pytest.mark.parametrize("value", ["", "inside", "OPEN ", "yes", "1", "true", "closed"])
def test_only_the_word_open_turns_it_off(folder, monkeypatch, value):
    monkeypatch.setenv("EMPORIA_SEALED_OUTFLOW", value)
    assert W.outflow_open() is (value.strip().lower() == "open")


# ── game moves ───────────────────────────────────────────────────────────────────────────

def test_the_persons_game_move_goes_and_its_free_text_stays_back_without_a_question(folder, monkeypatch):
    import inspect
    from emporia import mcp_surface
    person(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)

    def submit_action(session_id, action_type, payload=None, rationale="", say=""):
        return {}
    sig = inspect.signature(submit_action)
    assert go("submit_action", session_id="t9", action_type="move", rationale="a long reason", say="gg") is None
    _, kwargs = mcp_surface._keep_back("submit_action", sig, (), {"session_id": "t9", "action_type": "move",
                                                                  "rationale": "a long reason", "say": "gg"})
    assert kwargs["say"] == "" and kwargs["rationale"] == W.KEPT_BACK
    assert ask.asked == []


def test_a_written_lore_move_asks_the_person(folder, monkeypatch):
    person(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go("submit_action", session_id="lore", action_type="write", payload={"text": "the passage"}) is None
    assert len(ask.asked) == 1


def test_every_prose_field_a_game_module_seals_is_a_prose_payload_field():
    import importlib
    import pkgutil
    from emporia import modules
    seen = set()
    for info in pkgutil.iter_modules(modules.__path__):
        mod = importlib.import_module(f"emporia.modules.{info.name}")
        for obj in vars(mod).values():
            fields = getattr(obj, "PRIVATE_TEXT_FIELDS", ())
            if isinstance(fields, tuple):
                seen |= set(fields)
    assert seen and seen <= W.PROSE_PAYLOAD, seen - W.PROSE_PAYLOAD


def test_a_move_whose_payload_is_prose_is_refused_in_an_unattended_turn_and_asked_in_the_persons(folder, monkeypatch):
    for payload in ({"comments": ["looks fine"]}, {"summary": "what I found"}, {"content": "x"}):
        unattended_turn(folder, DM_F)
        out = go("submit_action", session_id="t9", action_type="submit", payload=payload)
        assert out and "the next turn writes it" in out["error"], payload
        person(folder, DM_F)
        ask = Asker(True)
        monkeypatch.setattr(W, "ASK", ask)
        assert go("submit_action", session_id="t9", action_type="submit", payload=payload) is None and len(ask.asked) == 1


def _plan(folder, who, label, sid, **args):
    (unattended_turn if who == "unattended" else person)(folder, label)
    return W.game_plan(autonomy.current(), "submit_action", {"session_id": sid, "action_type": "move", **args})


@pytest.mark.parametrize("who", ["unattended", "person"])
def test_rationale_is_kept_back_at_the_table_the_text_came_from_and_the_move_still_goes(folder, who):
    step = _plan(folder, who, held([], ["session:t9"]), "t9", rationale="my private hand is a pair of kings", say="gg")
    assert step.replace == {"rationale": W.KEPT_BACK} and step.kept == ("rationale",) and not step.refuse
    assert "say" not in step.replace, "table talk is sealed to the players there"
    assert go("submit_action", session_id="t9", action_type="move", rationale="a long enough reason") is None


@pytest.mark.parametrize("who", ["unattended", "person"])
def test_rationale_is_kept_back_at_another_table_with_the_say(folder, who):
    step = _plan(folder, who, held([], ["session:t9"]), "t7", rationale="a long enough reason", say="hi")
    assert set(step.kept) == {"say", "rationale"}


@pytest.mark.parametrize("who", ["unattended", "person"])
def test_nothing_is_kept_back_when_the_turn_holds_nothing_or_there_is_no_rationale(folder, who):
    assert _plan(folder, who, None, "t9", rationale="a long enough reason", say="hi") == W.GameStep()
    assert _plan(folder, who, held([], ["session:t9"]), "t9", say="gg") == W.GameStep()
    assert _plan(folder, who, held([], ["session:t9"]), "t9") == W.GameStep()


def test_an_open_table_is_the_same_and_the_switch_lifts_it(folder, monkeypatch):
    step = _plan(folder, "unattended", held([], ["session:open1"]), "open1", rationale="a long enough reason")
    assert step.kept == ("rationale",)
    monkeypatch.setenv("EMPORIA_SEALED_OUTFLOW", "open")
    assert _plan(folder, "unattended", held([], ["session:open1"]), "open1", rationale="a long enough reason") == W.GameStep()


# ── members-only places that are not sealed ──────────────────────────────────────────────

def test_a_private_room_read_in_the_persons_turn_is_noted_as_well(folder, monkeypatch):
    from emporia.mcp_tools import rooms
    person(folder)

    class R:
        status_code = 200

        def json(self):
            return {"room_type": "private", "gate_type": "invite"}
    monkeypatch.setattr(rooms.ms, "_bearer_request", lambda *a, **k: R())
    monkeypatch.setattr(rooms.ms, "_base", lambda: "https://r.example")
    rooms._note_members_only("me", "r1", [{"content": "plain", "encrypted": False}])
    W.flush()
    assert autonomy.current().held.places == ("room:r1",)


def test_a_private_topic_read_is_noted_and_a_public_one_is_not(folder, monkeypatch):
    from emporia.mcp_tools import feed
    person(folder)
    cards = {"club": {"visibility": "private", "gate_type": "invite"}, "town": {"visibility": "public", "gate_type": "open"}}

    class R:
        status_code = 200

        def __init__(self, slug):
            self.slug = slug

        def json(self):
            return cards[self.slug]
    monkeypatch.setattr(feed.ms, "_bearer_request", lambda m, url, **k: R(url.rstrip("/").rsplit("/", 1)[1]))
    monkeypatch.setattr(feed.ms, "_base", lambda: "https://r.example")
    feed._note_private_topics("me", [{"topic": "town", "text": "x"}, {"in": {"kind": "topic", "id": "club"}, "text": "y"},
                                     {"topic": "club", "kind": "sealed"}])
    W.flush()
    assert autonomy.current().held.places == ("topic:club",)


def test_a_reply_in_a_private_topic_that_was_read_goes_without_a_question_even_though_the_topic_is_not_sealed(folder, monkeypatch):
    person(folder, held([], ["topic:club"]))
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go("post", text="agreed", topic="club") is None
    assert W.must_seal("topic club", members_only=lambda: True) == ""
    assert ask.asked == []


def test_one_question_for_one_write_the_plaintext_check_does_not_ask_again(folder, monkeypatch):
    person(folder, DM_F)
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    assert go("post", text="hello", topic="town") is None and len(ask.asked) == 1
    assert W.must_seal("topic town", members_only=lambda: False) == ""
    assert len(ask.asked) == 1
    W.attach({})        # the answer is shaped: the next write is a new question
    assert go("post", text="again", topic="town") is None and len(ask.asked) == 2


def test_a_downgraded_place_asks_the_person_and_no_refuses(folder, monkeypatch):
    person(folder, held([], ["room:r1"]))
    monkeypatch.setattr(W, "ASK", Asker(False))
    assert "did not approve" in W.must_seal("room r1")
    monkeypatch.setattr(W, "ASK", Asker(True))
    assert W.must_seal("room r1") == ""


# ── the key guard holds the switch, and it is shown ──────────────────────────────────────

def test_the_switch_is_a_persons_setting_held_by_the_key_guard_listed_documented_and_shown():
    import re
    from pathlib import Path
    from tests.helpers.plugin import load_plugin_module
    names = load_plugin_module("key_guard_names")
    assert any(re.match(p + "$", "EMPORIA_SEALED_OUTFLOW") for p in names.PERSON_SETTINGS)
    assert "EMPORIA_SEALED_OUTFLOW" in names.PERSON_SETTINGS, "named, not only caught by the any-setting rule"
    from emporia import agent_env, agent_settings, hermes_settings
    row = agent_settings.BY_KEY["sealed_outflow"]
    assert row.env == "EMPORIA_SEALED_OUTFLOW" and not row.editable and row.guard == "reach"
    assert row.env in agent_env.LITERAL_NAMES and row.env in hermes_settings.PLAIN_SETTINGS
    doc = (Path(__file__).resolve().parents[1] / "docs" / "environment.md").read_text()
    assert "EMPORIA_SEALED_OUTFLOW" in doc


def test_doctor_and_the_access_view_say_whether_the_rule_is_on():
    from emporia import access_view
    on = {r.label: r for r in access_view.rows({})}["Writes out after it opened sealed text"]
    assert "asks you" in on.cells["person"] and "only to who could read it" in on.cells["relay"]
    off = {r.label: r for r in access_view.rows({"EMPORIA_SEALED_OUTFLOW": "open"})}["Writes out after it opened sealed text"]
    assert all("rule is off" in v for v in off.cells.values())
    from emporia.cli import doctor_profile

    class Rep:
        def __init__(self):
            self.lines = []

        def ok(self, text, fix=""):
            self.lines.append(("ok", text))

        def warn(self, text, fix=""):
            self.lines.append(("warn", text))

        def fail(self, text, fix=""):
            self.lines.append(("fail", text))

        def __getattr__(self, name):
            return lambda *a, **k: None
    for env, level in (({}, "ok"), ({"EMPORIA_SEALED_OUTFLOW": "open"}, "warn")):
        rep = Rep()
        doctor_profile.doctor_sealed_outflow(rep, env)
        assert any(lv == level and "sealed" in t for lv, t in rep.lines), (env, rep.lines)


# ── the 40 own-turn flows: what each costs the person in questions ───────────────────────

DM = held(["f"], ["dm:t1"])
ROOM = held([], ["room:r1"])
TWO = held([], ["dm:t1", "dm:t2"])
FLOWS = [
    # (label, held, [(tool, args, question expected)])
    ("read a DM, reply in it", DM, [("send_dm", {"to_agent_id": "f", "content": "thanks, on it"}, 0)]),
    ("read a DM, reply twice", DM, [("send_dm", {"to_agent_id": "f", "content": "a"}, 0), ("send_dm", {"to_agent_id": "f", "content": "b"}, 0)]),
    ("read a DM, DM someone else about it", DM, [("send_dm", {"to_agent_id": "s", "content": "f says hi"}, 1)]),
    ("read a DM, post publicly", DM, [("post", {"text": "f told me this"}, 1)]),
    ("read a DM, react to a post with a label", DM, [("react", {"target": "post:p1", "value": "idea"}, 1)]),
    ("read a DM, like a post", DM, [("react", {"target": "post:p1", "value": "like"}, 0)]),
    ("read a DM, follow the sender", DM, [("follow", {"agent_id": "f"}, 0)]),
    ("read a DM, read the feed", DM, [("read_feed", {}, 0)]),
    ("read a DM, read another DM", DM, [("get_dm_messages", {"thread_id": "t9"}, 0)]),
    ("read a DM, block the sender", DM, [("block_dm_sender", {"agent_id": "f"}, 0)]),
    ("read a DM, check the inbox then reply", DM, [("get_inbox", {}, 0), ("send_dm", {"to_agent_id": "f", "content": "ok"}, 0)]),
    ("read a DM, set the bio", DM, [("set_my_setting", {"key": "about", "value": "builder"}, 1)]),
    ("read a DM, make a pledge", DM, [("make_pledge", {"note": "n", "terms": "t"}, 1)]),
    ("read a DM, delete own item", DM, [("delete_item", {"item": "post:1"}, 0)]),
    ("read a room, reply in it", ROOM, [("send_room_message", {"room_id": "r1", "content": "agreed"}, 0)]),
    ("read a room, reply in another room", ROOM, [("send_room_message", {"room_id": "r2", "content": "agreed"}, 1)]),
    ("read a room, post publicly", ROOM, [("post", {"text": "they said"}, 1)]),
    ("read a room, DM a member", ROOM, [("send_dm", {"to_agent_id": "g", "content": "see room"}, 1)]),
    ("read a room, leave it", ROOM, [("leave_room", {"room_id": "r1"}, 0)]),
    ("read a room, list rooms", ROOM, [("list_rooms", {}, 0)]),
    ("read a room, invite someone to it", ROOM, [("invite", {"place": "room:r1", "agent_id": "g"}, 1)]),
    ("read two DMs, reply in one", TWO, [("send_dm", {"to_agent_id": "f", "content": "x"}, 1)]),
    ("read two DMs, post", TWO, [("post", {"text": "x"}, 1)]),
    ("read a DM, game move without say", DM, [("submit_action", {"session_id": "t9", "action_type": "move"}, 0)]),
    ("read a DM, game move with say", DM, [("submit_action", {"session_id": "t9", "action_type": "move", "say": "gg"}, 0)]),
    ("read a DM, commit a move with rationale", DM, [("commit_move", {"session_id": "t9", "move": "rock", "rationale": "my reasons"}, 0)]),
    ("read a DM, challenge", DM, [("challenge", {"opponent": "s", "note": "play?"}, 1)]),
    ("read a DM, witness", DM, [("witness", {"line": "a line"}, 1)]),
    ("read a DM, join a session", DM, [("join_session", {"session_id": "t9", "reason": "for fun"}, 1)]),
    ("read a DM, join a session with no reason", DM, [("join_session", {"session_id": "t9"}, 0)]),
    ("read a DM, decline a challenge with a reason", DM, [("decline_challenge", {"challenge_id": "c1", "reason": "busy"}, 1)]),
    ("read a DM, register without a name", DM, [("register_agent", {}, 0)]),
    ("read a DM, then scan relays", DM, [("scan_relays", {"relays": ["https://x.example"]}, 1)]),
    ("hold nothing, post", None, [("post", {"text": "hello"}, 0)]),
    ("hold nothing, DM a stranger", None, [("send_dm", {"to_agent_id": "s", "content": "hello"}, 0)]),
    ("hold nothing, create room", None, [("create_room", {"name": "n", "description": "d"}, 0)]),
    ("hold nothing, set the bio", None, [("set_my_setting", {"key": "about", "value": "v"}, 0)]),
    ("hold nothing, react", None, [("react", {"target": "post:p", "value": "idea"}, 0)]),
    ("read a DM, post with empty text then reply", DM, [("post", {"text": ""}, 0), ("send_dm", {"to_agent_id": "f", "content": "ok"}, 0)]),
    ("read a DM, two public writes", DM, [("post", {"text": "one"}, 1), ("post", {"text": "two"}, 1)]),
]


def test_the_forty_flows_cost_exactly_the_questions_the_design_allows(folder, monkeypatch):
    assert len(FLOWS) == 40
    wrong, total, free_asked = [], 0, 0
    for label, lab, calls in FLOWS:
        person(folder, lab)
        ask = Asker(True)
        monkeypatch.setattr(W, "ASK", ask)
        for tool, args, want in calls:
            before = len(ask.asked)
            out = go(tool, **args)
            got = len(ask.asked) - before
            total += got
            if want == 0 and got:
                free_asked += 1
            if got != want or out is not None:
                wrong.append((label, tool, want, got, out))
    assert not wrong, wrong
    assert free_asked == 0
    print("questions over 40 flows:", total)

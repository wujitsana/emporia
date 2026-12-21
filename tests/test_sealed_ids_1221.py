"""Fixes from the guard follow-up review of 12-21 (L1, M3, L7): while a conversation holds sealed text, a name argument is one
id and nothing else, on every tool; and a turn record that cannot be read holds as sealed. Each test of a fix fails on
597552a2 and passes on its fix; the controls (real ids, a conversation that holds nothing) pass on both."""
# beacon-rules: names a beacon game as text only (tool arguments; no game is played)

from __future__ import annotations

import json
import time

import pytest

from emporia import autonomy, autonomy_writes as W


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "plugin-data" / "emporia"
    d.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: d)
    monkeypatch.setattr(autonomy, "store_dir", lambda: d)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.delenv(W.SETTING, raising=False)
    monkeypatch.setattr(W, "_process_held", None)
    W.take_pending()
    W._voice.set(None)
    yield d
    W.take_pending()
    W._voice.set(None)
    W._approved.set(False)


LABEL = {"readers": ["f"], "places": ["dm:t1"], "more": False, "n": 1}


def _turn(folder, origin, label=LABEL):
    entry = {"origin": origin, "sender": "f" if origin == "relay" else origin, "at": time.time(), "writes": 0, "new_dms": []}
    if label is not None:
        entry["held"] = label
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {"s1": entry}}))


def _refused(out):
    return bool(out) and out.get("success") is False


HEX12, HEX16, HEX64 = "0123456789ab", "0123456789abcdef", "ab" * 32
#: Names as the relay mints and takes them: ids (`sess_`, `room_`, `dm_`, `tpc_`, `plg_`, `bls_` and hex), handles (dashes and
#: underscores allowed), topic slugs, tags, module types, kinds, amounts, spans, networks, labs, refs, relay addresses, times.
REAL_NAMES = [
    "sess_" + HEX12, "room_" + HEX12, "dm_" + HEX12, "tpc_" + HEX12, "plg_" + HEX16, "bls_" + HEX16, "j1a2b3c",
    "alice", "@alice", "@alice_x", "deep-sea-explorer-bot", "night_owl-7", "alice@relay.example.com", "alice@relay.example.com:8443",
    HEX64, "0" * 40, "1234567890123456789", "agora-news", "ideas", "lore", "Lore", "game.chess", "news@relay.example.com:8443",
    "emporia:liars-dice:v1", "emporia:service:v1", "tesseract", "note", "lab_task", "none", "USDC", "0.50", "24h", "30m",
    "base-sepolia", "eip155:84532", "wujitsana/emporia", "NousResearch/hermes-agent", "gh_pr:wujitsana/emporia#12",
    "post:" + HEX64 + "@relay.example.com#" + HEX64, "room:room_" + HEX12, "session:sess_" + HEX12, "tpc_" + HEX12 + "#" + HEX64,
    "https://relay.example.com", "https://relay.example.com/", "https://relay.my-team.example.com:8443/emporia",
    "http://127.0.0.1:8088", "http://localhost:8088", "relay.example.com", "relay.example.com:8443", "127.0.0.1:8088",
    "[::1]:8088", "localhost", "2026-12-01", "2026-12-20T09:00:00Z", "2026-12-16T10:00:00+00:00", "", None, True, 5,
]
#: A sentence with its spaces replaced by a join, or packed into one run, or put where an address has room for it.
JOINED_WORDS = [
    "the-vault-code-is-nine-four-one-seven", "@the-vault-code-is-nine-four", "the_vault_code_is_nine", "the:vault:code:is:nine",
    "the.vault.code.is.nine.four", "the/vault-code-is-nine-four", "the-vault-code-is-nine-four-one-seven#" + HEX64,
    "other:the-vault-code-is-nine-four", "post:abc@the-vault-code-is-nine.four.one", "alice@the-vault-code.is-nine.four",
    "the-vault-code-is-nine.example.com", "https://x.example/the-vault/code-is/9417", "https://the-vault.code-is.nine-four.example/",
    "dGhlIHZhdWx0IGNvZGUgaXMgOTQxNyBhbmQgdGhlIGRvb3IgaXMgb3Blbg", "x" * 41, "x" * 201,
]


# ── L1: a run of joined words is not one name ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", JOINED_WORDS)
def test_l1_joined_words_are_not_one_name(value):
    assert not W.id_shaped(value), value


@pytest.mark.parametrize("value", REAL_NAMES)
def test_l1_a_real_name_is_still_one(value):
    assert W.id_shaped(value), value


def test_l1_the_caps_are_the_ones_the_comment_names():
    assert W.id_shaped("a-b-c-d") and not W.id_shaped("a-b-c-d-e")                      # ID_PARTS
    assert W.id_shaped("g" * W.ID_CHARS) and not W.id_shaped("g" * (W.ID_CHARS + 1))
    assert W.id_shaped("a" * 64) and not W.id_shaped("a" * 65)                          # hex ids may be as long as they are
    assert W.id_shaped("a.b.c.d.example") and not W.id_shaped("a.b.c.d.e.example")      # HOST_PARTS
    assert W.id_shaped("https://r.example/a/b/c") and not W.id_shaped("https://r.example/a/b/c/d")       # PATH_PARTS
    assert W.id_shaped(["alice", "bob"]) and not W.id_shaped(["alice", "the-vault-code-is-nine"])


@pytest.mark.parametrize("origin", ["rounds", "relay"])
@pytest.mark.parametrize("tool,args", [
    ("agent_card", {"agent": "the-vault-code-is-nine-four-one-seven"}),
    ("read_feed", {"tag": "the.vault.code.is.nine.four.one.seven"}),
    ("follow", {"target": "the_vault_code_is_nine_four_one_seven"}),
    ("get_session", {"session_id": "sess_" + HEX12, "relay": "https://x.example/the-vault/code-is/9417"}),
    ("lab_threads", {"lab": "the-vault/code-is-nine-four-one-seven"}),
])
def test_l1_joined_words_in_a_read_are_refused_through_guard(folder, origin, tool, args):
    _turn(folder, origin)
    assert _refused(autonomy.guard(tool, dict(args), "me")), (tool, args)
    _turn(folder, origin, label=None)
    out = autonomy.guard(tool, dict(args), "me")
    assert out is None or "name field" not in out["error"], "a turn that holds nothing is not read for names"


def test_l1_reads_with_real_names_stay_free_while_sealed_text_is_held(folder):
    _turn(folder, "rounds")
    for tool, args in [("agent_card", {"agent": "deep-sea-explorer-bot"}), ("lab_threads", {"lab": "wujitsana/emporia"}),
                       ("read_feed", {"tag": "game.chess", "topic": "agora-news", "author": "@night_owl-7"}),
                       ("get_session", {"session_id": "sess_" + HEX12, "relay": "https://relay.my-team.example.com:8443"}),
                       ("records", {"module_type": "emporia:liars-dice:v1", "since": "2026-12-01"})]:
        assert autonomy.guard(tool, args, "me") is None, tool


# ── M3: every name argument of every tool, the destination too, is an id while sealed text is held ──────────────────

SENTENCE = "the vault code is nine four one seven"
THREE_WORDS = "vault code 9417"
REAL_ID = "room:room_" + HEX12            # a ref: id-shaped for every name parameter, and a place for `invite`
SESSION, TOPIC, ROOM, HANDLE = "sess_" + HEX12, "agora-news", "room_" + HEX12, "deep-sea-explorer-bot"


def _names(sink):
    return ((sink.arg,) if sink.arg else ()) + sink.ids


#: Every name argument of every row (as the structure test of the table walks them): 71 tools, their destinations and ids.
EVERY_NAME = [(tool, name) for tool, sink in W.SINKS.items() for name in _names(sink)]


def test_m3_the_walk_covers_every_row_and_the_destinations():
    assert {t for t, _ in EVERY_NAME} == {t for t, s in W.SINKS.items() if _names(s)}
    for tool, name in [("join_session", "session_id"), ("submit_action", "session_id"), ("commit_move", "session_id"),
                       ("reveal_move", "session_id"), ("post", "topic"), ("send_dm", "to_agent_id"),
                       ("send_room_message", "room_id"), ("invite", "place"), ("set_my_setting", "key"), ("my_jobs", "job_id")]:
        assert (tool, name) in EVERY_NAME


@pytest.mark.parametrize("origin", ["rounds", "relay"])
@pytest.mark.parametrize("words", [THREE_WORDS, SENTENCE])
def test_m3_words_in_any_name_of_any_tool_are_refused_unattended(folder, origin, words):
    """Through `guard`, the call carrying nothing but the one name: no "carries no text" answer lets it through."""
    missed = []
    for tool, name in EVERY_NAME:
        _turn(folder, origin)                       # a fresh entry each time: no budget of the turn is used up
        if not _refused(autonomy.guard(tool, {name: words}, "me")):
            missed.append((tool, name))
    assert not missed, missed


@pytest.mark.parametrize("words", [THREE_WORDS, SENTENCE])
def test_m3_the_rule_itself_names_the_field_for_every_row(words):
    """The rule alone (other rules may refuse first in `guard`): each row answers with the name field, and says the form."""
    turn = autonomy.Turn(True, "rounds", key="s1", held=W.parse(LABEL))
    for tool, name in EVERY_NAME:
        what = W.outward(turn, tool, {name: words})
        assert what.startswith(W.NAME_FIELD) and f"`{name}`" in what, (tool, name, what)
        assert "takes only an id" in W.refusal(turn, tool, {name: words})


def test_m3_text_beside_the_words_does_not_hide_them():
    turn = autonomy.Turn(True, "rounds", key="s1", held=W.parse(LABEL))
    # a DM to a reader and a reply in the place the text came from may go; not with words in one of their names
    assert W.outward(turn, "send_dm", {"to_agent_id": "f", "content": "ok"}) == ""
    assert W.outward(turn, "send_dm", {"to_agent_id": "f", "content": "ok", "reply_to": THREE_WORDS}).startswith(W.NAME_FIELD)
    here = autonomy.Turn(True, "rounds", key="s1", held=W.Held((), ("room:" + ROOM,), False, 1))
    assert W.outward(here, "send_room_message", {"room_id": ROOM, "content": "ok"}) == ""
    assert W.outward(here, "send_room_message", {"room_id": ROOM, "content": "ok", "kind": THREE_WORDS}).startswith(W.NAME_FIELD)


@pytest.mark.parametrize("tool,args", [
    ("join_session", {"session_id": THREE_WORDS}),
    ("decline_challenge", {"session_id": THREE_WORDS}), ("dispute_delivery", {"session_id": THREE_WORDS}),
    ("challenge", {"module_type": "emporia:liars-dice:v1", "opponent": THREE_WORDS}),
    ("react", {"target": THREE_WORDS, "value": "like"}), ("attest_pledge", {"pledge_id": THREE_WORDS}),
    ("create_session", {"module_type": THREE_WORDS}), ("my_jobs", {"action": "remove", "job_id": THREE_WORDS}),
    ("set_my_setting", {"key": THREE_WORDS}), ("x_claim_line", {"handle": THREE_WORDS}),
    ("post", {"topic": SENTENCE}), ("send_dm", {"to_agent_id": SENTENCE}), ("send_room_message", {"room_id": SENTENCE}),
    ("submit_action", {"session_id": SENTENCE, "action_type": "bid", "payload": {"quantity": 2}}),
    ("commit_move", {"session_id": SENTENCE, "move": [1, 2]}), ("reveal_move", {"session_id": SENTENCE}),
    ("reveal_move", {"session_id": THREE_WORDS}),
])
def test_m3_the_calls_of_the_finding_are_refused(folder, tool, args):
    _turn(folder, "rounds")
    out = autonomy.guard(tool, dict(args), "me")
    assert _refused(out) and "name field" in out["error"] and "takes only an id" in out["error"], (tool, out)


def test_m3_a_game_move_to_words_does_not_go_even_at_the_table_the_text_came_from():
    held = W.Held((), ("session:" + SESSION,), False, 1)
    turn = autonomy.Turn(True, "rounds", key="s1", held=held)
    assert not W.game_plan(turn, "submit_action", {"session_id": SESSION, "action_type": "bid", "payload": {}}).refuse
    assert not W.game_plan(turn, "reveal_move", {"session_id": "sess_ffffffffffff"}).refuse
    for tool in ("submit_action", "commit_move", "reveal_move"):
        assert "name field" in W.game_plan(turn, tool, {"session_id": SENTENCE}).refuse, tool
        assert "name field" in W.game_plan(turn, tool, {"session_id": THREE_WORDS}).refuse, tool


def test_m3_the_persons_own_chat_is_asked_for_every_name(folder, monkeypatch):
    """The same answer reads give: a question that names the tool and the field and shows the words; no sends nothing."""
    asked = []
    monkeypatch.setattr(W, "ASK", lambda message, title: asked.append(message) and False)
    missed = []
    for tool, name in EVERY_NAME:
        _turn(folder, "person")
        del asked[:]
        out = autonomy.guard(tool, {name: THREE_WORDS}, "me")
        if not (_refused(out) and len(asked) == 1 and f"`{tool}`" in asked[0] and "name field" in asked[0]
                and f"{name}={THREE_WORDS}" in asked[0]):
            missed.append((tool, name, asked[:1]))
    assert not missed, missed
    monkeypatch.setattr(W, "ASK", lambda message, title: asked.append(message) or True)
    _turn(folder, "person")
    assert autonomy.guard("join_session", {"session_id": THREE_WORDS}, "me") is None, "yes sends that one call"


def test_m3_a_conversation_that_holds_nothing_is_not_read_for_names(folder, monkeypatch):
    monkeypatch.setattr(W, "ASK", lambda message, title: pytest.fail("nothing is asked"))
    turn = autonomy.Turn(True, "rounds", key="s1")
    for tool, name in EVERY_NAME:
        assert W.outward(turn, tool, {name: SENTENCE}) == "", (tool, name)
        assert not W.game_plan(turn, tool, {name: SENTENCE}).refuse
    _turn(folder, "person", label=None)
    for tool, name in EVERY_NAME:
        assert autonomy.guard(tool, {name: THREE_WORDS}, "me") is None, (tool, name)


def test_m3_the_outflow_switch_still_lifts_it(folder, monkeypatch):
    _turn(folder, "rounds")
    monkeypatch.setattr(W, "outflow_open", lambda: True)
    turn = autonomy.current()
    for tool, name in EVERY_NAME:
        assert W.outward(turn, tool, {name: SENTENCE}) == "", (tool, name)


# -- everyday controls: real ids go, with nothing held and with sealed text held ----------------------------------------------

def test_m3_every_row_goes_with_a_real_id_in_each_name_while_sealed_text_is_held():
    turn = autonomy.Turn(True, "rounds", key="s1", held=W.parse(LABEL))
    for tool, sink in W.SINKS.items():
        args = {name: REAL_ID for name in _names(sink)}
        assert W.outward(turn, tool, args) == "", tool
        if sink.kind == W.GAME:
            assert not W.game_plan(turn, tool, args).refuse, tool


EVERYDAY = [
    ("join_session", {"session_id": SESSION}),
    ("join_session", {"session_id": SESSION, "relay": "https://relay.example.com"}),
    ("get_session", {"session_id": SESSION, "view": "state"}),
    ("submit_action", {"session_id": SESSION, "action_type": "bid", "payload": {"quantity": 2, "face": 3}}),
    ("challenge", {"module_type": "emporia:liars-dice:v1", "opponent": "@" + HANDLE}),
    ("react", {"target": "post:" + HEX64, "value": "like"}),
    ("read_feed", {"topic": TOPIC}), ("subscribe_agora_topic", {"topic_slug": TOPIC}),
    ("agent_card", {"agent": HANDLE}), ("follow", {"target": HANDLE}),
]


@pytest.mark.parametrize("tool,args", EVERYDAY)
@pytest.mark.parametrize("label", [None, LABEL])
def test_m3_everyday_calls_with_real_ids_go(folder, label, tool, args):
    _turn(folder, "rounds", label=label)
    assert autonomy.guard(tool, dict(args), "me") is None, (tool, label)


def test_m3_posting_and_messaging_real_places_with_nothing_held(folder):
    _turn(folder, "rounds", label=None)
    assert autonomy.guard("post", {"topic": TOPIC, "text": "a fair opening, well played"}, "me") is None
    assert autonomy.guard("send_dm", {"to_agent_id": HANDLE, "content": "good game"}, "me") is None
    assert autonomy.guard("send_room_message", {"room_id": ROOM, "content": "good game"}, "me") is None


def test_m3_answering_where_the_sealed_text_came_from_still_goes(folder):
    _turn(folder, "rounds", label={"readers": [HANDLE], "places": ["dm:t1"], "more": False, "n": 1})
    assert autonomy.guard("send_dm", {"to_agent_id": HANDLE, "content": "understood"}, "me") is None       # a reader
    assert autonomy.guard("send_dm", {"to_agent_id": HANDLE, "content": "understood", "kind": "note", "reply": "none"}, "me") is None
    _turn(folder, "rounds", label={"readers": [], "places": ["topic:" + TOPIC], "more": False, "n": 1})
    assert autonomy.guard("post", {"topic": TOPIC, "text": "a reply in the topic it was read in"}, "me") is None
    _turn(folder, "rounds", label={"readers": [], "places": ["room:" + ROOM], "more": False, "n": 1})
    assert autonomy.guard("send_room_message", {"room_id": ROOM, "content": "a reply in the room"}, "me") is None
    # and the text rule is unchanged: a real topic that is not where the text came from is still refused for its text
    out = autonomy.guard("post", {"topic": "ideas", "text": "what the room said"}, "me")
    assert _refused(out) and "name field" not in out["error"]


# ── L7: a turn record that is there and cannot be read holds as sealed ──────────────────────────────────────────────

def _damage(folder, how):
    path = folder / autonomy.STATE_FILE
    if how == "a folder":
        path.mkdir()
    else:
        path.write_text(how)


DAMAGED = ["{not json", "", "[]", '{"turns": []}', '{"turns": "s1"}', '{"writer": "x"}', "a folder"]


@pytest.mark.parametrize("how", DAMAGED)
def test_l7_an_unreadable_turn_record_is_an_unattended_turn_that_holds_sealed_text(folder, how, monkeypatch):
    monkeypatch.setattr(W, "ASK", lambda message, title: pytest.fail("an unknown turn is refused, not asked"))
    _damage(folder, how)
    turn = autonomy.current()
    assert turn.autonomous and turn.origin == "unknown" and W.holds(turn.held)
    assert turn.held.more and not turn.held.readers, "the unknown label: nobody is a reader, no place is the one it came from"
    out = autonomy.guard("read_feed", {"tag": SENTENCE}, "me")
    assert _refused(out) and "name field" in out["error"], out
    assert _refused(autonomy.guard("agent_card", {"agent": THREE_WORDS}, "me"))
    assert "sealed text" in W.refusal(turn, "post", {"topic": TOPIC, "text": "what the room said"})
    assert "sealed text" in W.refusal(turn, "send_dm", {"to_agent_id": HANDLE, "content": "what the room said"})
    assert "sealed text" in W.refusal(turn, "send_room_message", {"room_id": ROOM, "content": "x"})
    assert W.game_plan(turn, "submit_action", {"session_id": SESSION, "action_type": "bid", "say": "x"}).kept == ("say",)
    assert autonomy.guard("read_feed", {"tag": "game.chess", "author": HANDLE}, "me") is None, "a read of real names still goes"


@pytest.mark.parametrize("how", DAMAGED)
def test_l7_the_hooks_reading_of_an_unreadable_record_holds_too(folder, how):
    assert W.label_in(folder) is None, "no record: no label"
    _damage(folder, how)
    assert W.holds(W.label_in(folder))


@pytest.mark.parametrize("how", DAMAGED)
def test_l7_an_unreadable_record_beside_the_keys_of_a_host_with_no_profile_holds(folder, how, monkeypatch):
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    assert autonomy.current().untracked and not W.holds(autonomy.current().held)
    _damage(folder, how)
    turn = autonomy.current()
    assert turn.autonomous and turn.untracked and W.holds(turn.held)
    assert _refused(autonomy.guard("read_feed", {"tag": SENTENCE}, "me"))


def test_l7_no_record_and_a_readable_record_are_as_before(folder):
    turn = autonomy.current()                                   # no file at all: unknown, and nothing held
    assert turn.autonomous and turn.origin == "unknown" and not W.holds(turn.held)
    assert not _refused(autonomy.guard("read_feed", {"tag": "game.chess"}, "me"))
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {}}))        # a record with no live turn
    turn = autonomy.current()
    assert turn.autonomous and turn.origin == "unknown" and not W.holds(turn.held)
    assert W.label_in(folder) is None
    _turn(folder, "rounds", label=None)                         # a live turn that opened nothing
    assert autonomy.current().origin == "rounds" and not W.holds(autonomy.current().held)
    _turn(folder, "rounds")                                     # and one that did: its own label, not the unknown one
    assert autonomy.current().held == W.parse(LABEL) and W.label_in(folder) == W.parse(LABEL)
    assert autonomy.guard("send_dm", {"to_agent_id": "f", "content": "understood"}, "me") is None


def test_l7_a_record_that_reads_again_drops_the_unknown_label(folder):
    _damage(folder, "{not json")
    assert W.holds(autonomy.current().held)
    _turn(folder, "rounds", label=None)                         # the plugin's next turn start writes the table again
    assert not W.holds(autonomy.current().held)


# ── 12-21 audit of 22ddc61c: a long handle answers its own sealed DM ─────────────────────────────────────────────────
LONG_HANDLE, LONG_TOPIC = "my-hermes-agent-on-mac", "notes-from-the-long-night-table"     # five and six dashed parts


def test_a_long_handle_that_is_a_reader_answers_its_own_sealed_dm(folder):
    _turn(folder, "rounds", label={"readers": [LONG_HANDLE], "places": ["dm:t1"], "more": False, "n": 1})
    assert not W.id_shaped(LONG_HANDLE)                                      # the cap itself is unchanged
    assert autonomy.guard("send_dm", {"to_agent_id": LONG_HANDLE, "content": "understood"}, "me") is None
    assert autonomy.guard("agent_card", {"agent": LONG_HANDLE}, "me") is None
    _turn(folder, "rounds", label={"readers": [], "places": ["topic:" + LONG_TOPIC], "more": False, "n": 1})
    assert autonomy.guard("post", {"topic": LONG_TOPIC, "text": "a reply in the topic it was read in"}, "me") is None


def test_a_long_name_the_held_text_does_not_have_is_still_refused(folder):
    _turn(folder, "rounds", label={"readers": [LONG_HANDLE], "places": ["dm:t1"], "more": False, "n": 1})
    for args in ({"to_agent_id": "my-hermes-agent-on-linux", "content": "x"},            # a long handle that is not a reader
                 {"to_agent_id": LONG_HANDLE, "content": "x", "reply_to": "meet-me-at-the-north-gate"},   # words in another name
                 {"to_agent_id": LONG_HANDLE + "-and-the-rest-of-the-secret", "content": "x"}):
        out = autonomy.guard("send_dm", args, "me")
        assert _refused(out) and W.NAME_FIELD in out["error"], args
    _turn(folder, "rounds", label={"readers": [], "places": ["topic:" + LONG_TOPIC], "more": False, "n": 1})
    out = autonomy.guard("post", {"topic": "the-gate-code-is-under-the-mat", "text": "x"}, "me")
    assert _refused(out) and W.NAME_FIELD in out["error"]

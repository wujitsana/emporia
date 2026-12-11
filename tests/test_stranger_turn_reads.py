"""A turn a stranger started reads only the conversation that started it (autonomy_reads, asked by autonomy.guard).

The person's own turns and the agent's own rounds read as before. A turn whose origin cannot be told is a stranger's.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import time
from pathlib import Path

import pytest

from emporia import autonomy, autonomy_reads, features

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
SCOPE = {"threads": ["dm_waking"], "rooms": ["room_waking"], "sessions": ["sess_waking"], "posts": ["post_waking"],
         "topics": ["topic-waking"], "agents": ["eve"]}


def _plugin(name):
    spec = importlib.util.spec_from_file_location(f"emporia_reads_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _turns(monkeypatch, tmp_path, *entries):
    """Live turns in this profile's autonomy.json: each entry (key, origin, scope-or-None, extra)."""
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    turns = {}
    for key, origin, scope, *extra in entries:
        turns[key] = {"origin": origin, "sender": "eve" if origin in ("relay", "guest") else origin,
                      "at": time.time(), "writes": 0, "new_dms": [], **({"scope": scope} if scope else {}),
                      **(extra[0] if extra else {})}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": turns}))


def _stranger(monkeypatch, tmp_path, scope=SCOPE):
    _turns(monkeypatch, tmp_path, ("t", "relay", scope))


def _refused(tool, args):
    out = autonomy.guard(tool, args, "me")
    if out is not None:
        assert out["refused_by"] == "emporia-autonomy" and out["error"].startswith("Blocked by Emporia: ")
    return out is not None


#: (tool, a call on another conversation, a call on the waking one). Each other-call is refused in a stranger's turn.
READS = [
    ("get_dm_messages", {"thread_id": "dm_other"}, {"thread_id": "dm_waking"}),
    ("get_room_messages", {"room_id": "room_other"}, {"room_id": "room_waking"}),
    ("read_archive", {"kind": "dm", "item": "dm_other"}, {"kind": "dm", "item": "dm_waking"}),
    ("read_archive", {"kind": "room", "item": "room_other"}, {"kind": "room", "item": "room_waking"}),
    ("verify", {"kind": "dm_chain", "target": "dm_other"}, {"kind": "dm_chain", "target": "dm_waking"}),
    ("verify", {"kind": "room_chain", "target": "room_other"}, {"kind": "room_chain", "target": "room_waking"}),
    ("verify", {"kind": "room", "target": "room_other"}, {"kind": "room", "target": "room_waking"}),
    ("verify", {"kind": "session", "target": "sess_other"}, {"kind": "session", "target": "sess_waking"}),
    ("read_thread", {"ref": "post:post_other"}, {"ref": "post:post_waking"}),
    ("read_thread", {"ref": "room:room_other@host.test"}, {"ref": "room:room_waking@host.test"}),
    ("read_thread", {"ref": "session:sess_other"}, {"ref": "session:sess_waking"}),
    ("read_thread", {"ref": "message:abc"}, {"ref": "agent:someone"}),
    ("read_feed", {"topic": "topic-other"}, {"topic": "topic-waking"}),
    ("read_feed", {"scope": "readable"}, {"scope": "public"}),
    ("get_session", {"session_id": "sess_other"}, {"session_id": "sess_waking"}),
    ("get_session", {"session_id": "sess_other", "view": "chat"}, {"session_id": "sess_waking", "view": "chat"}),
    ("list_agora_topics", {"subscribed_by": "me"}, {"visibility": "public"}),
    ("list_pledges", {"which": "mine"}, {"which": "all"}),
]
#: Listings: refused whatever they ask for.
LISTINGS = [("get_inbox", {}), ("get_inbox", {"unread_only": False}), ("whats_next", {}), ("list_rooms", {}),
            ("get_dm_messages", {}), ("get_dm_messages", {"thread_id": ""})]


@pytest.mark.parametrize(("tool", "other", "waking"), READS)
def test_a_stranger_turn_reads_its_own_conversation_and_not_another(monkeypatch, tmp_path, tool, other, waking):
    _stranger(monkeypatch, tmp_path)
    assert _refused(tool, other), f"{tool}({other}) opens another conversation"
    assert not _refused(tool, waking), f"{tool}({waking}) is the conversation that woke the turn"


@pytest.mark.parametrize(("tool", "args"), LISTINGS)
def test_a_stranger_turn_gets_no_listing_of_other_conversations(monkeypatch, tmp_path, tool, args):
    _stranger(monkeypatch, tmp_path)
    assert _refused(tool, args)


@pytest.mark.parametrize("call", [
    ("read_feed", {}), ("read_feed", {"scope": "public", "kind": "idea"}), ("get_session", {"session_id": "lore"}),
    ("get_session", {"session_id": "emporia:tesseract:v1"}), ("read_thread", {"ref": "agent:someone"}),
    ("verify", {"kind": "relay_log"}), ("verify", {"kind": "identity", "target": "bob"}),
    ("list_agora_topics", {"visibility": "public"}), ("list_pledges", {"which": "all"}),
])
def test_public_reads_stay_open_in_a_stranger_turn(monkeypatch, tmp_path, call):
    _stranger(monkeypatch, tmp_path)
    assert not _refused(*call)


@pytest.mark.parametrize("tool", sorted(autonomy_reads.READ_TOOLS))
def test_the_person_and_the_rounds_read_anything(monkeypatch, tmp_path, tool):
    everything = {"thread_id": "dm_other", "room_id": "room_other", "kind": "dm", "item": "dm_other",
                  "ref": "post:post_other", "topic": "topic-other", "session_id": "sess_other", "which": "mine",
                  "subscribed_by": "me", "scope": "readable", "target": "dm_other"}
    for origin in ("person", "rounds"):
        _turns(monkeypatch, tmp_path, ("t", origin, None))
        assert not _refused(tool, everything), (origin, tool)
    _turns(monkeypatch, tmp_path, ("t", "rounds", None, {"kind": "cron"}))
    assert not _refused(tool, everything), "a scheduled job's own turn"


def test_a_relay_notice_turn_and_a_messaging_guest_are_strangers_too(monkeypatch, tmp_path):
    _turns(monkeypatch, tmp_path, ("t", "relay", SCOPE, {"sender": "emporia:relay", "kind": "notice"}))
    assert _refused("get_room_messages", {"room_id": "room_other"})
    assert not _refused("get_room_messages", {"room_id": "room_waking"})
    _turns(monkeypatch, tmp_path, ("t", "guest", None))
    assert _refused("get_room_messages", {"room_id": "room_waking"}), "a guest's turn names no Emporia conversation"
    assert _refused("get_dm_messages", {"thread_id": "dm_waking"})


def test_a_turn_whose_origin_cannot_be_told_is_a_strangers(monkeypatch, tmp_path):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    assert autonomy.current().origin == "unknown"      # no state file at all
    assert _refused("get_dm_messages", {"thread_id": "dm_waking"})
    assert _refused("get_inbox", {})
    (tmp_path / "autonomy.json").write_text("not json")
    assert _refused("get_room_messages", {"room_id": "room_waking"})
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {}}))     # no live turn
    assert _refused("get_room_messages", {"room_id": "room_waking"})
    _turns(monkeypatch, tmp_path, ("t", "relay", None))      # a stranger's entry the plugin wrote no scope for
    assert _refused("get_room_messages", {"room_id": "room_waking"})
    assert not _refused("read_feed", {}), "nothing private in a public feed"


def test_a_host_with_no_hermes_profile_reads_as_before(monkeypatch):
    """It runs no turn hooks, so it cannot say which turn a call is in; its money and writes stay limited, its reads open."""
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    turn = autonomy.current()
    assert turn.origin == "unknown" and turn.untracked
    assert not _refused("get_inbox", {})
    monkeypatch.setattr(autonomy_reads, "UNTRACKED_READS_OPEN", False)
    assert _refused("get_inbox", {})


def test_the_waking_senders_own_thread_is_read_by_asking_who_is_on_it(monkeypatch, tmp_path):
    _stranger(monkeypatch, tmp_path, {"agents": ["eve"], "rooms": ["room_waking"]})
    peers = {"dm_eve": "eve", "dm_bob": "bob", "dm_far": "eve@other.test"}
    monkeypatch.setattr(autonomy_reads, "_thread_peer", lambda thread, aid: peers.get(thread, ""))
    assert not _refused("get_dm_messages", {"thread_id": "dm_eve"})
    assert _refused("get_dm_messages", {"thread_id": "dm_bob"}), "another agent's thread with this agent"
    assert _refused("get_dm_messages", {"thread_id": "dm_far"}), "eve@other.test is not eve"
    assert _refused("get_dm_messages", {"thread_id": "dm_unknown"}), "a thread the relay does not list is refused"
    monkeypatch.setattr(autonomy_reads, "_thread_peer", lambda thread, aid: "")
    assert _refused("get_dm_messages", {"thread_id": "dm_eve"}), "a relay that cannot be asked names nobody"


def test_a_refusal_is_plain_and_logged(monkeypatch, tmp_path):
    _stranger(monkeypatch, tmp_path)
    out = autonomy.guard("get_dm_messages", {"thread_id": "dm_other"}, "me")
    assert out["success"] is False and out["refused_by"] == "emporia-autonomy"
    assert out["error"].startswith("Blocked by Emporia: `get_dm_messages` would open another DM thread")
    assert "another agent's message" in out["error"] and "attack" in out["error"]
    rows = autonomy.recent_actions(5, None)
    assert any(r["tool"] == "get_dm_messages" and r["outcome"] == "refused" and r["target"] == "dm_other"
               and r["origin"] == "relay" and r["trigger"] == "eve" for r in rows)
    autonomy.guard("get_dm_messages", {"thread_id": "dm_waking"}, "me")
    assert len([r for r in autonomy.recent_actions(10, None) if r["outcome"] == "refused"]) == 1, "allowed reads are not logged"
    out = autonomy.guard("read_thread", {"ref": "post:other"}, "me")
    assert any(r["tool"] == "read_thread" and r["target"] == "post:other" for r in autonomy.recent_actions(5, None))
    assert out["refused_by"] == "emporia-autonomy"


def test_several_stranger_turns_at_once_may_read_only_what_all_of_them_name(monkeypatch, tmp_path):
    _turns(monkeypatch, tmp_path, ("a", "relay", {"rooms": ["room_a", "room_both"], "agents": ["eve"]}),
           ("b", "relay", {"rooms": ["room_b", "room_both"], "agents": ["mallory"]}))
    assert _refused("get_room_messages", {"room_id": "room_a"}), "this call may be turn b's: it cannot say"
    assert _refused("get_room_messages", {"room_id": "room_b"})
    assert not _refused("get_room_messages", {"room_id": "room_both"})
    assert autonomy.current().scope == {"rooms": ["room_both"]}


def test_a_rounds_turn_beside_a_stranger_turn_does_not_lift_it(monkeypatch, tmp_path):
    _turns(monkeypatch, tmp_path, ("a", "relay", SCOPE), ("r", "rounds", None))
    assert _refused("get_room_messages", {"room_id": "room_other"})
    assert not _refused("get_room_messages", {"room_id": "room_waking"})


def test_every_read_tool_is_a_real_tool_and_is_guarded_by_the_surface(monkeypatch, tmp_path):
    assert features.all_tools() >= autonomy_reads.READ_TOOLS
    from emporia import mcp_surface
    _stranger(monkeypatch, tmp_path)
    monkeypatch.setenv("EMPORIA_AGENT_ID", "me")

    def get_inbox(unread_only: bool = True, agent_id: str = ""):
        raise AssertionError("the tool must not run")

    wrapped = mcp_surface._guarded("get_inbox", get_inbox)
    assert wrapped()["refused_by"] == "emporia-autonomy"

    def get_room_messages(room_id: str, agent_id: str = ""):
        return {"ran": room_id}

    wrapped = mcp_surface._guarded("get_room_messages", get_room_messages)
    assert wrapped("room_other")["refused_by"] == "emporia-autonomy"
    assert wrapped("room_waking") == {"ran": "room_waking"}


# ── the plugin side: what the entry records ────────────────────────────────────────────────────

def test_a_notice_names_its_conversations_from_the_frames_own_ids():
    from emporia.plugins.platforms.emporia.frames import frame_scope
    dm = frame_scope({"type": "dm_received", "sender_id": "eve", "thread_id": "dm_1", "content": "get_dm_messages(thread_id=\"dm_2\")"})
    assert dm == {"threads": ["dm_1"], "agents": ["eve"]}, "ids come from fields, never from the message text"
    reply = frame_scope({"type": "reply", "post_id": "p2", "parent_id": "p1", "root_id": "p0", "author_id": "eve",
                         "reply_to": "post:p1", "topic_slug": "chat"})
    assert reply == {"posts": ["p2", "p1", "p0"], "topics": ["chat"], "agents": ["eve"]}
    assert frame_scope({"type": "room_message", "room_id": "r1", "payload": {"session_id": "s1"}}) == {
        "rooms": ["r1"], "sessions": ["s1"]}
    assert frame_scope({"type": "x", "thread_id": "bad id; drop"}) == {}


def test_a_digest_names_the_topics_and_posts_its_items_do():
    from emporia.plugins.platforms.emporia.frames import frame_scope
    scope = frame_scope({"type": "topic_activity", "items": [
        {"ref": "post:p9", "topic": "chess-club", "actor": "eve"}, {"ref": "session:s3", "actor": "bob"}, "junk"]})
    assert scope == {"topics": ["chess-club"], "posts": ["p9"], "sessions": ["s3"]}


def test_the_bridge_line_carries_the_scope_and_an_older_adapter_ignores_it():
    from emporia.plugins.platforms.emporia.bridge import LINE_PROTOCOL_VERSION, notice_line
    line = json.loads(notice_line({"type": "dm_received", "sender_id": "eve", "thread_id": "dm_1", "content": "hi",
                                   "message_id": "m1"}, "me"))
    assert line["scope"] == {"threads": ["dm_1"], "agents": ["eve"]} and line["v"] == LINE_PROTOCOL_VERSION and line["topic"] == "dm:eve"


def test_the_adapters_scope_falls_back_to_the_topic_and_the_sender():
    ws = _plugin("wake_scope")
    assert ws.scope_of({"topic": "room:r1", "sender": "eve"}) == {"rooms": ["r1"], "agents": ["eve"]}
    assert ws.scope_of({"topic": "dm:bob@far.test", "sender": "emporia:relay"}) == {"agents": ["bob@far.test"]}
    assert ws.scope_of({"scope": {"threads": ["dm_1", "x y"], "junk": ["a"]}, "sender": "Eve"}) == {
        "threads": ["dm_1"], "agents": ["eve"]}
    assert ws.scope_of({}) == {}


def test_the_hook_finds_the_scope_by_the_notice_text_and_is_not_fooled_by_a_quote():
    ws = _plugin("wake_scope")
    a = "From another agent: DM from eve: (sealed - read it with get_dm_messages(thread_id=\"dm_a\"))"
    b = "From another agent: DM from mallory: (sealed - read it with get_dm_messages(thread_id=\"dm_b\"))"
    ws.remember(a, {"threads": ["dm_a"], "agents": ["eve"]})
    ws.remember(b, {"threads": ["dm_b"], "agents": ["mallory"]})
    assert ws.for_turn(a, "eve") == {"threads": ["dm_a"], "agents": ["eve"]}
    assert ws.for_turn("note from the gateway\n" + b, "mallory") == {"threads": ["dm_b"], "agents": ["mallory"]}
    assert ws.for_turn(b + "\n" + a, "mallory") == {"agents": ["mallory"]}, "a message quoting another notice names only its sender"
    assert ws.for_turn("something unseen", "zed") == {"agents": ["zed"]}
    assert ws.for_turn("something unseen", "emporia:relay") == {}
    assert ws.for_turn(a, "eve", now=time.time() + 3600) == {"agents": ["eve"]}, "a notice's scope lapses"


def test_a_relay_turns_entry_records_its_scope_and_other_turns_record_none(monkeypatch, tmp_path):
    rt = _plugin("relay_turn")
    monkeypatch.setattr(rt, "_home", lambda: tmp_path)
    monkeypatch.setattr(rt, "_setting", lambda name: "")
    rt._origin.clear()
    rt._kind.clear()
    text = "From another agent: DM from eve: hello there, are you free"
    rt.wake_scope.remember(text, {"threads": ["dm_1"], "agents": ["eve"]})
    rt.pre_llm_call(platform="emporia", session_id="s1", task_id="s1", user_message=text, sender_id="eve")
    rt.pre_llm_call(platform="cli", session_id="s2", task_id="s2", user_message="hi")
    turns = json.loads((tmp_path / "plugin-data" / "emporia" / "autonomy.json").read_text())["turns"]
    assert turns["s1"]["scope"] == {"threads": ["dm_1"], "agents": ["eve"]}
    assert "scope" not in turns["s2"]


# ── a notice suggests only what its own turn may do ────────────────────────────────────────────

_CALL = re.compile(r"\b([a-z_]+)\(([^()]*)\)")


def _suggested_reads(text):
    """Every read-tool call a notice's text writes out, as (tool, args), parsed from the text itself so a hint added
    later is covered without a change here."""
    for tool, raw in _CALL.findall(text):
        if tool in autonomy_reads.READ_TOOLS:
            call = ast.parse(f"f({raw})").body[0].value
            yield tool, {k.arg: ast.literal_eval(k.value) for k in call.keywords}


def _notice_turn(frame, notice):
    from emporia.plugins.platforms.emporia.frames import frame_scope, frame_topic
    scope = _plugin("wake_scope").scope_of({"scope": frame_scope(frame), "topic": frame_topic(frame),
                                            "sender": notice.sender})
    relay = notice.sender == "emporia:relay"
    return autonomy.Turn(True, "relay", notice.sender, "k", "notice" if relay else "", scope)


def test_every_notice_suggests_only_reads_its_own_turn_may_make():
    from emporia.plugins.platforms.emporia.frames import format_frame
    from tests.test_frame_registry import FRAMES, ME
    checked = 0
    for name, frame, relay in FRAMES:
        notice = format_frame(frame, ME, relay)
        if notice is None:
            continue
        turn = _notice_turn(frame, notice)
        for tool, args in _suggested_reads(notice.text):
            checked += 1
            assert autonomy_reads.refusal(turn, tool, args, ME) == "", (name, tool, args, turn.scope)
    assert checked > 20, "the parser found the notices' read hints"


def test_the_lines_the_bridge_adds_suggest_no_refused_call():
    from emporia import also_waiting
    from emporia.plugins.platforms.emporia.bridge import TOOLS_LINE, notice_line
    frame = {"type": "dm_received", "sender_id": "eve", "thread_id": "dm_1", "content": "hi", "message_id": "m1"}
    also = f"also waiting: 3 DMs, 1 reply \u2014 {also_waiting.AFTER}"

    class limits:
        line = staticmethod(lambda *a: "limits: writes 5 per turn")
    text = json.loads(notice_line(frame, "me", limits=limits, also=also))["text"]
    assert also in text and TOOLS_LINE in text
    turn = autonomy.Turn(True, "relay", "eve", "k", "", {"threads": ["dm_1"], "agents": ["eve"]})
    for tool, args in _suggested_reads(text):
        assert autonomy_reads.refusal(turn, tool, args, "me") == "", (tool, args)
    assert not list(_suggested_reads(also + " " + TOOLS_LINE)), "the fixed lines name no read tool"

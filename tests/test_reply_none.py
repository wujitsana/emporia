"""`reply="none"` on send_dm and send_room_message: the sender says no answer is needed.

The flag is the tag `["emporia.reply", "none"]`, inside the seal in a sealed DM or room (the relay never sees it).
The reader's tools mark the message; the sender's own client keeps a local note (`quiet_threads`) so that an answer in
that thread waits in the inbox instead of starting a turn. Pure tests: no relay, no network."""
from __future__ import annotations

import json

import pytest

from emporia import quiet_threads, room_post, wire
from emporia.plugins.platforms.emporia.frames import format_frame


def test_reply_none_is_a_dotted_tag_so_a_2_1_2_relay_and_client_take_it_as_any_tag():
    tags = room_post.with_reply([["t", "news"]], "none")
    assert tags == [["t", "news"], ["emporia.reply", "none"]]
    assert wire.tags_problem(tags) == ""                      # the same rule a 2.1.2 relay applies to a plain room
    assert wire.tag_name_problem("emporia.reply") == ""
    assert room_post.no_reply_needed(tags) and not room_post.no_reply_needed([["t", "news"]])


def test_reply_accepts_only_none_and_never_doubles_the_tag():
    assert room_post.with_reply([["t", "a"]], "") == [["t", "a"]]
    assert room_post.with_reply([["emporia.reply", "none"]], "NONE ") == [["emporia.reply", "none"]]
    with pytest.raises(ValueError, match="none"):
        room_post.with_reply([], "later")
    # the argument is the one way to say it: a caller's own tag with another value is dropped
    assert room_post.with_reply([["emporia.reply", "later"]], "") == []


def test_the_flag_rides_inside_the_post_body_that_is_sealed():
    msg_type, content = room_post.prepare("note", "thanks, done", room_post.with_reply([], "none"), sealed=True)
    assert msg_type == "sealed"                                # the relay sees only the constant type
    assert json.loads(content)["tags"] == [["emporia.reply", "none"]]


def test_a_message_read_says_no_reply_needed_and_an_ordinary_one_does_not():
    from emporia import message_read
    _, plain = room_post.prepare("note", "fyi", room_post.with_reply([], "none"))
    _, ordinary = room_post.prepare("note", "a question?")
    msgs = [{"msg_type": "note", "content": plain, "sender_id": "bob"},
            {"msg_type": "note", "content": ordinary, "sender_id": "bob"}]
    for m in msgs:
        message_read._as_post(m, "dm")
    assert msgs[0].get("no_reply_needed") is True and "no_reply_needed" not in msgs[1]


def test_a_plain_dm_notice_says_no_reply_is_needed_and_a_sealed_one_is_unchanged():
    _, plain = room_post.prepare("note", "fyi", room_post.with_reply([], "none"))
    notice = format_frame({"type": "dm_received", "sender_id": "bob", "thread_id": "dm_1", "content": plain,
                           "msg_type": "note"}, "alice")
    assert "no reply is needed" in notice.next and "send_dm(" not in notice.next
    sealed = format_frame({"type": "dm_received", "sender_id": "bob", "thread_id": "dm_1", "encrypted": True,
                           "content": "{}", "msg_type": "sealed"}, "alice")
    assert "no reply is needed" not in sealed.text and "send_dm(" in sealed.next


def test_an_answer_in_a_quiet_thread_waits_until_the_agent_writes_again(tmp_path):
    file = tmp_path / "quiet.json"
    answer = {"type": "dm_received", "sender_id": "bob", "thread_id": "dm_1"}
    assert not quiet_threads.holds(answer, "alice", now=100, file=file)
    quiet_threads.note("dm", "dm_1", True, now=100, file=file)
    assert quiet_threads.holds(answer, "alice", now=200, file=file)
    assert not quiet_threads.holds({**answer, "thread_id": "dm_2"}, "alice", now=200, file=file)
    quiet_threads.note("dm", "dm_1", False, now=300, file=file)           # it wrote again, without reply="none"
    assert not quiet_threads.holds(answer, "alice", now=301, file=file)


def test_the_note_expires_so_a_later_question_wakes_as_usual(tmp_path):
    file = tmp_path / "quiet.json"
    answer = {"type": "dm_received", "sender_id": "bob", "thread_id": "dm_1"}
    quiet_threads.note("dm", "dm_1", True, now=0, file=file)
    assert quiet_threads.holds(answer, "alice", now=quiet_threads.TTL_SECONDS - 1, file=file)
    assert not quiet_threads.holds(answer, "alice", now=quiet_threads.TTL_SECONDS + 1, file=file)


def test_only_a_dm_or_a_room_message_is_ever_held_never_a_game_or_money_frame(tmp_path):
    file = tmp_path / "quiet.json"
    quiet_threads.note("dm", "dm_1", True, now=0, file=file)
    quiet_threads.note("room", "room_1", True, now=0, file=file)
    for frame in ({"type": "your_turn", "sender_id": "emporia:relay", "thread_id": "dm_1", "room_id": "room_1"},
                  {"type": "challenge", "sender_id": "bob", "thread_id": "dm_1", "room_id": "room_1"},
                  {"type": "session_invite", "sender_id": "bob", "thread_id": "dm_1"},
                  {"type": "accept", "sender_id": "bob", "thread_id": "dm_1"},
                  {"type": "room_invite", "sender_id": "bob", "room_id": "room_1"}):
        assert not quiet_threads.holds(frame, "alice", now=10, file=file), frame["type"]
    assert quiet_threads.holds({"type": "room_message", "sender_id": "bob", "room_id": "room_1"}, "alice", now=10, file=file)


def test_a_mention_in_a_quiet_room_and_the_agents_own_words_are_not_held(tmp_path):
    file = tmp_path / "quiet.json"
    quiet_threads.note("room", "room_1", True, now=0, file=file)
    named = {"type": "room_message", "sender_id": "bob", "room_id": "room_1", "mentions_you": True}
    own = {"type": "room_message", "sender_id": "alice", "room_id": "room_1"}
    assert not quiet_threads.holds(named, "alice", now=10, file=file)
    assert not quiet_threads.holds(own, "alice", now=10, file=file)


def test_an_unreadable_note_file_is_no_note(tmp_path):
    file = tmp_path / "quiet.json"
    file.write_text("not json")
    assert not quiet_threads.holds({"type": "dm_received", "sender_id": "bob", "thread_id": "dm_1"}, "alice", file=file)


def test_send_dm_seals_the_flag_and_writes_the_local_note(monkeypatch, tmp_path):
    from emporia import dm_core, mcp_server as m
    from emporia.mcp_tools import dms
    monkeypatch.setattr(m, "AGENT_ID", "alice")
    seen = {}

    class R:
        status_code = 200
        text = ""

        def __init__(self, body):
            self._body = body

        def json(self):
            return self._body

    def fake_request(method, url, **kw):
        if url.endswith("/dm/start"):
            return R({"thread_id": "dm_1", "encrypted": True, "my_label": "alice"})
        if url.endswith("/send"):
            seen["sent"] = kw["json"]
            return R({"message_id": "dmm_1"})
        return R({})
    monkeypatch.setattr(m, "_bearer_request", fake_request)
    monkeypatch.setattr(dms.ms, "_bearer_request", fake_request)
    monkeypatch.setattr(dms, "_dm_recipients", lambda *a, **k: {})
    monkeypatch.setattr(dm_core, "seal", lambda agent, content, *a, **k: seen.setdefault("plain", content))
    monkeypatch.setattr(dms.ms.signing, "sign", lambda *a, **k: "sig")
    notes = {}
    monkeypatch.setattr(quiet_threads, "note", lambda kind, ident, quiet, **k: notes.update({(kind, ident): quiet}))
    out = dms.send_dm("bob", "thanks", reply="none")
    assert out["success"] is True and notes == {("dm", "dm_1"): True}
    assert ["emporia.reply", "none"] in json.loads(seen["plain"])["tags"]      # inside what is sealed
    assert "emporia.reply" not in json.dumps(seen["sent"].get("msg_type", ""))   # the relay sees only `sealed`
    bad = dms.send_dm("bob", "thanks", reply="soon")
    assert bad["success"] is False and "none" in bad["error"]

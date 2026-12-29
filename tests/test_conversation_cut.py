"""A conversation ends when it has been quiet or has grown large, not at midnight; a room's notice asks for only what
is new (`conversations.py`, `frames_room.py`). No Hermes, no relay."""
from __future__ import annotations

import datetime as dt
import json

import pytest
from tests.helpers.plugin import load_plugin_module

conv = load_plugin_module("conversations", "emporia_conversations_{name}")
PREFIX = "emporia:alice"
LATE = dt.datetime(2026, 11, 14, 23, 58, tzinfo=dt.UTC)


def _make(folder):
    folder.mkdir(parents=True, exist_ok=True)


class Talk:
    """The adapter's two calls; a new `Talk` on the same folder is a restarted or rebuilt adapter."""

    def __init__(self, folder):
        self.path = folder / conv.FILE

    def at(self, topic, seconds=0, chars=100):
        return conv.choose(PREFIX, topic, self.path, _make, chars, LATE + dt.timedelta(seconds=seconds))[0]

    def reply(self, chat_id, seconds, chars):
        conv.replied(self.path, PREFIX, chat_id, chars, _make, LATE + dt.timedelta(seconds=seconds))


@pytest.mark.parametrize("topic", ["dm:bob", "room:r1", "agora:duel", "post:p1", None])
def test_midnight_does_not_cut(tmp_path, topic):
    talk = Talk(tmp_path)
    assert talk.at(topic) == talk.at(topic, 240)          # 23:58 and 00:02
    assert talk.at(topic).endswith(":2026-11-14T235800")


def test_six_quiet_hours_end_it_and_less_does_not(tmp_path):
    talk = Talk(tmp_path)
    first = talk.at("dm:bob")
    assert talk.at("dm:bob", conv.IDLE_S - 1) == first
    assert talk.at("dm:bob", 2 * conv.IDLE_S - 2) == first, "counted from the last notice, not the first"
    assert talk.at("dm:bob", 3 * conv.IDLE_S) != first


def test_a_reply_keeps_it_open_and_counts_toward_its_size(tmp_path):
    talk = Talk(tmp_path)
    first = talk.at("dm:bob")
    talk.reply(first, conv.IDLE_S - 1, 10)
    assert talk.at("dm:bob", conv.IDLE_S + 60) == first
    talk.reply(first, conv.IDLE_S + 61, conv.MAX_CHARS)
    assert talk.at("dm:bob", conv.IDLE_S + 62) != first


def test_a_large_conversation_ends(tmp_path):
    talk = Talk(tmp_path)
    first = talk.at("room:r1", chars=conv.MAX_CHARS - 1)
    assert talk.at("room:r1", 1, chars=1) == first
    second = talk.at("room:r1", 2)
    assert second != first and talk.at("room:r1", 3) == second


def test_a_restart_keeps_it(tmp_path):
    assert Talk(tmp_path).at("dm:bob") == Talk(tmp_path).at("dm:bob", 3600)


def test_a_game_keeps_one_id_and_is_not_recorded(tmp_path):
    talk = Talk(tmp_path)
    assert talk.at("session:sess_1") == talk.at("session:sess_1", 30 * 86400) == f"{PREFIX}:session:sess_1"
    assert not talk.path.exists()


def test_two_places_never_share_an_id(tmp_path):
    talk = Talk(tmp_path)
    places = ["dm:bob", "dm:carol", "room:bob", "room:r1", "room:r1:2026-11-14", "room:r1:2026-11-14T235800",
              "agora:r1", "post:r1", None]
    ids = [talk.at(p) for p in places]
    assert len(set(ids)) == len(places)
    assert [talk.at(p, 60) for p in places] == ids, "each keeps its own"


@pytest.mark.parametrize("hostile", ["dm:bob\n", "dm:a b", "x:bob", "dm:" + "a" * 91, "dm:../x y", 7, ["dm:bob"]])
def test_a_hostile_topic_is_the_general_conversation(tmp_path, hostile):
    talk = Talk(tmp_path)
    assert talk.at(hostile) == talk.at(None)


@pytest.mark.parametrize("broken", ["{not json", "[1]", "\\x00"])
def test_a_damaged_record_is_started_afresh(tmp_path, broken):
    talk = Talk(tmp_path)
    talk.path.write_text(broken)
    talk.reply(f"{PREFIX}:dm:bob:2026-11-14", 0, 10)          # a reply raises nothing
    first = talk.at("dm:bob")
    assert first == f"{PREFIX}:dm:bob:2026-11-14T235800"
    assert talk.at("dm:bob", 240) == first, "past midnight it is the same conversation again"


def test_a_record_that_cannot_be_written_goes_by_the_date(tmp_path):
    def refuse(folder):
        raise OSError("read-only")

    assert conv.choose(PREFIX, "dm:bob", tmp_path / conv.FILE, refuse, 1, LATE)[0] == f"{PREFIX}:dm:bob:2026-11-14"
    assert conv.choose(PREFIX, "dm:bob", None, _make, 1, LATE)[0] == f"{PREFIX}:dm:bob:2026-11-14"


def test_a_record_that_keeps_failing_is_said_once_until_it_works_again(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(conv, "_failing", False)

    def refuse(folder):
        raise OSError("read-only")

    def go(make):
        conv.choose(PREFIX, "dm:bob", tmp_path / conv.FILE, make, 1, LATE)
        return sum("cannot be kept" in r.message for r in caplog.records)

    assert [go(refuse), go(refuse), go(_make), go(refuse)] == [1, 1, 1, 2]


def test_a_row_chooses_nothing_but_a_time(tmp_path):
    talk = Talk(tmp_path)
    talk.path.write_text(json.dumps({"dm:bob": {"stamp": "x:dm:carol", "last": LATE.timestamp(), "chars": 0}}))
    assert talk.at("dm:bob") == f"{PREFIX}:dm:bob:2026-11-14T235800"


def test_the_record_is_bounded_and_private(tmp_path):
    talk = Talk(tmp_path)
    for i in range(conv.MAX_ROWS + 5):
        talk.at(f"dm:a{i}", i)
    rows = json.loads(talk.path.read_text())
    assert len(rows) == conv.MAX_ROWS and "dm:a0" not in rows
    assert talk.path.stat().st_mode & 0o077 == 0
    talk.at("dm:z", 3 * conv.IDLE_S)
    assert list(json.loads(talk.path.read_text())) == ["dm:z"], "closed conversations are dropped"


def test_a_rooms_notices_name_a_small_read_and_say_how_to_read_only_the_new():
    from emporia.plugins.platforms.emporia import frames
    base = {"sender_id": "bob", "room_id": "r1"}
    for frame in ({"type": "room_message", "content": "hi"}, {"type": "room_message", "content": "x", "encrypted": True},
                  {"type": "room_message", "content": "alice?", "mentions_you": True, "preview": "alice?"}):
        text = frames.format_frame({**base, **frame}, "alice").text
        assert 'get_room_messages(room_id="r1"' in text and "limit=10)" in text and "since=" in text, text


@pytest.mark.parametrize("sent", [{"next_since": 12}, {}])          # today's relay, and one that says no more
def test_the_named_read_and_since_say_when_there_is_more(monkeypatch, sent):
    from emporia import mcp_server as ms
    from emporia import identity, message_read
    from emporia.mcp_tools import rooms
    asked = []
    rows = [{"message_id": f"m{i}", "sender_id": "bob", "seq": i, "created_at": f"t{i:02}"} for i in range(3, 13)]

    def request(method, url, **kw):
        asked.append(kw["params"])
        return type("R", (), {"status_code": 200, "json": lambda self: {"messages": [dict(m) for m in rows], **sent}})()

    monkeypatch.setattr(ms, "_bearer_request", request)
    monkeypatch.setattr(ms, "_sender_public_key", lambda *a, **k: "")
    monkeypatch.setattr(rooms, "acting_agent", lambda a: "alice")
    monkeypatch.setattr(rooms, "_note_members_only", lambda *a: None)
    monkeypatch.setattr(identity, "encryption_private_keys", lambda a: [])
    monkeypatch.setattr(message_read, "annotate_messages", lambda *a, **k: None)
    first = rooms.get_room_messages("r1", limit=10)
    assert first["older"] == {"before": "t03", "before_seq": 3} and "after_seq" not in asked[-1]
    after = rooms.get_room_messages("r1", limit=10, since=2)
    assert asked[-1]["after_seq"] == 2 and asked[-1]["limit"] == 10 and asked[-1]["mark_read"] == 1
    assert after["newer"] == {"since": sent.get("next_since")} and "older" not in after

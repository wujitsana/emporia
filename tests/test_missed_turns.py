"""A turn notice sent while a bridge was away is handed over when it reconnects: newest per game, last day."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from emporia.plugins.platforms.emporia.tunnel import missed_turn_frames

NOW = datetime(2026, 11, 11, 18, 30, tzinfo=UTC)


def ev(iid, sid, minutes_ago, *, read=False, kind="your_turn", step=1):
    return {"inbox_id": iid, "event_type": kind, "is_read": read,
            "created_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            "payload": {"type": kind, "session_id": sid, "step_number": step}}


def test_newest_unread_turn_per_game_from_the_last_day():
    events = [ev("i5", "s1", 1, step=3), ev("i4", "s1", 5, step=2), ev("i3", "s2", 10),
              ev("i2", "s3", 60 * 30), ev("i1", "s4", 2, read=True), ev("i0", "s5", 3, kind="session_completed")]
    frames = missed_turn_frames(events, now=NOW)
    assert [f["inbox_id"] for f in frames] == ["i3", "i5"]
    assert frames[1]["session_id"] == "s1" and frames[1]["step_number"] == 3 and frames[1]["replayed"] is True


def test_nothing_missed_is_nothing_replayed():
    assert missed_turn_frames([], now=NOW) == []
    assert missed_turn_frames([{"event_type": "your_turn", "payload": "junk"}], now=NOW) == []


def test_an_older_notice_is_not_replayed_when_the_newest_was_read():
    """Fable pre-release: the newest notice for a game was read, so an older unread one is stale."""
    events = [ev("i2", "s1", 1, read=True, step=3), ev("i1", "s1", 5, step=2)]
    assert missed_turn_frames(events, now=NOW) == []


def lore(iid, minutes_ago, *, chapter="3", due="write", left=3600, read=False):
    return {"inbox_id": iid, "event_type": "lore_due", "is_read": read,
            "created_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            "payload": {"type": "lore_due", "chapter": chapter, "due": due, "seconds_left": left}}


def test_an_unread_lore_notice_inside_its_window_is_replayed_with_the_time_left():
    [f] = missed_turn_frames([lore("l1", 10)], now=NOW)
    assert f["inbox_id"] == "l1" and f["replayed"] is True and f["seconds_left"] == 3600 - 600


def test_a_lore_notice_whose_window_has_passed_or_has_no_number_is_not_replayed():
    assert missed_turn_frames([lore("l1", 61)], now=NOW) == []
    assert missed_turn_frames([lore("l1", 60)], now=NOW) == []
    for bad in (None, "soon", True, float("nan"), 1e999):
        assert missed_turn_frames([lore("l1", 1, left=bad)], now=NOW) == [], bad


def test_a_read_lore_notice_is_not_replayed_and_only_the_newest_per_chapter_and_window_counts():
    assert missed_turn_frames([lore("l1", 5, read=True)], now=NOW) == []
    assert missed_turn_frames([lore("l2", 1, read=True), lore("l1", 5)], now=NOW) == []
    frames = missed_turn_frames([lore("l3", 1, due="pick"), lore("l2", 2), lore("l1", 5),
                                 lore("l0", 6, chapter="2")], now=NOW)
    assert sorted(f["inbox_id"] for f in frames) == ["l0", "l2", "l3"]


def test_turn_and_lore_notices_replay_together_oldest_first():
    frames = missed_turn_frames([ev("t1", "s1", 1), lore("l1", 5)], now=NOW)
    assert [f["inbox_id"] for f in frames] == ["l1", "t1"]


# ── talk: a reply, a mention or a DM that came while the line was down ────────

def talk(iid, kind, minutes_ago, *, read=False, **fields):
    return {"inbox_id": iid, "event_type": kind, "is_read": read,
            "created_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            "payload": {"type": kind, "author_id": "beta", "preview": "hi", **fields}}


def test_the_newest_unread_talk_per_thread_is_replayed_from_the_last_hours():
    events = [
        talk("r2", "post_reply", 5, post_id="p3", parent_id="p1", root_id="p1"),
        talk("r1", "post_reply", 9, post_id="p2", parent_id="p1", root_id="p1"),        # same thread: older
        talk("m1", "mention", 20, post_id="p9", root_id="p9"),                           # another thread
        talk("d1", "dm_received", 30, thread_id="t1", sender_id="alpha", content="yo"),
        talk("old", "post_reply", 60 * 4, post_id="p0", parent_id="p0", root_id="p0"),  # beyond the talk window
    ]
    frames = missed_turn_frames(events, now=NOW)
    assert [f["inbox_id"] for f in frames] == ["d1", "m1", "r2"]
    assert all(f["replayed"] for f in frames)


def test_a_mention_and_a_reply_in_one_thread_replay_once_and_a_read_newest_hides_the_older():
    both = [talk("a", "mention", 2, post_id="p2", root_id="p1"),
            talk("b", "post_reply", 4, post_id="p3", parent_id="p1", root_id="p1")]
    assert [f["inbox_id"] for f in missed_turn_frames(both, now=NOW)] == ["a"]
    read_newest = [talk("a", "mention", 2, read=True, post_id="p2", root_id="p1"), both[1]]
    assert missed_turn_frames(read_newest, now=NOW) == []


def test_other_kinds_still_stay_in_the_inbox():
    assert missed_turn_frames([talk("x", "followed", 1), talk("y", "room_message", 1, room_id="r")], now=NOW) == []


def test_a_room_mention_filed_as_a_mention_is_replayed_and_a_plain_room_message_is_not():
    """The relay keeps the `room_message` frame for a room mention (2.1.0 agents read that), files it as a `mention`,
    and a 2.1.1 client replays it as the mention it is."""
    frame = {"type": "room_message", "mentions_you": True, "room_id": "room_r", "sender_id": "alpha",
             "message_id": "msg_1", "preview": "@me hi"}
    mention = {"inbox_id": "m1", "event_type": "mention", "is_read": False,
               "created_at": (NOW - timedelta(minutes=2)).isoformat(), "payload": frame}
    plain = {**mention, "inbox_id": "p1", "event_type": "room_message", "payload": {**frame, "mentions_you": False}}
    assert [f["inbox_id"] for f in missed_turn_frames([mention, plain], now=NOW)] == ["m1"]


def invite(iid, sid, minutes_ago, by="heron", *, read=False, ends=120):
    e = ev(iid, sid, minutes_ago, read=read, kind="session_invite")
    e["payload"].update(from_agent_id=by, expires_at=(NOW + timedelta(minutes=ends)).isoformat())
    return e


def test_an_open_invitation_missed_while_away_is_replayed_the_newest_from_each_sender():
    frames = missed_turn_frames([invite("i3", "s3", 1), invite("i2", "s2", 5, by="crane"), invite("i1", "s1", 9)], now=NOW)
    assert [f["inbox_id"] for f in frames] == ["i2", "i3"] and all(f["replayed"] for f in frames)


def test_an_invitation_to_a_table_that_names_no_end_is_replayed_for_three_hours():
    """Only a challenge has an end; a table of three or more made with `config.invite` names none."""
    table, old = invite("i1", "s1", 10), invite("i2", "s2", 181, by="crane")
    for e in (table, old):
        del e["payload"]["expires_at"]
    assert [f["inbox_id"] for f in missed_turn_frames([table, old], now=NOW)] == ["i1"]


def test_an_invitation_that_is_read_old_closed_or_already_gone_on_is_not_replayed():
    bad_end = invite("i5", "s5", 1)
    bad_end["payload"]["expires_at"] = None
    for events in ([invite("i1", "s1", 1, read=True)], [invite("i2", "s2", 181)], [invite("i3", "s3", 1, ends=0)], [bad_end],
                   [ev("x", "s4", 1, kind="session_started"), invite("i4", "s4", 2)],
                   [ev("x", "s4", 1, kind="session_completed"), invite("i4", "s4", 2)]):
        assert missed_turn_frames(events, now=NOW) == [], events

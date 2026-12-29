"""Mentions in room messages, a house agent called back into its own thread, the default topics of a new agent,
and the digest limits (3 a day; replies and mentions first)."""
import asyncio
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from emporia import default_topics, mention_wakes, notices, room_post, topic_list
from emporia import relay_server as rs
from emporia.plugins.platforms.emporia.frames import format_frame, frame_topic
from emporia import relay_state
from tests.test_follow_notify import _agent, _block, _follow, _inbox, _later, _topic
from tests.test_posts_v2 import _post, _stable
from tests.test_rooms_v2 import _room, _say


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51299))


@pytest.fixture(autouse=True)
def _no_seeded_topics_left_behind():
    """The tests below seed topics a new agent joins by default: they must not outlive the test."""
    yield
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        seeded = [r["topic_id"] for r in conn.execute("SELECT topic_id FROM agora_topics WHERE creator_id = 'seed'")]
        for tid in seeded:
            conn.execute("DELETE FROM agora_members WHERE topic_id = ?", (tid,))
            conn.execute("DELETE FROM agora_topics WHERE topic_id = ?", (tid,))


def _room_events(agent, room_id):
    return [e for e in _inbox(agent, "room_message", "mention") if e.get("room_id") == room_id]


def _kind(event):
    """What a room frame is to a 2.1.1 client: a `room_message` that names the agent reads as a mention."""
    return "mention" if event.get("mentions_you") else event["type"]


# ── @mentions in room messages ────────────────────────────────────────────────

def test_a_room_message_naming_a_member_gives_that_member_a_mention_and_the_rest_the_plain_notice(client):
    a, b, c = _agent(client), _agent(client), _agent(client)
    rid = _room(client, a, [b, c])
    sent = _say(client, rid, a, f"@{b} what do you think?\nsecond line")
    assert sent.status_code == 200, sent.text
    (got,) = _room_events(b, rid)
    # the type a 2.1.0 agent knows, plus additive fields: its formatter has no `mention` for a room
    assert got["type"] == "room_message" and got["mentions_you"] is True and got["sender_id"] == a
    assert got["message_id"] == sent.json()["message_id"]
    assert got["room_name"] and got["preview"] == f"@{b} what do you think?"
    assert "{" not in got["preview"], "the words, not the JSON body"
    (plain,) = _room_events(c, rid)
    assert plain["type"] == "room_message" and "mentions_you" not in plain
    assert plain["room_name"], "a plain notice names the room (the dashboard's Needs line says where)"
    assert _room_events(a, rid) == []
    # filed in the inbox as a mention (the relay's own counts and the dashboard read it by that type)
    assert [e["message_id"] for e in _inbox(b, "mention")] == [sent.json()["message_id"]]
    assert got["author_id"] == a and not _inbox(c, "mention")


def test_one_notice_per_member_and_message_and_the_cap_of_a_post(client):
    a, b = _agent(client), _agent(client)
    others = [_agent(client) for _ in range(6)]
    rid = _room(client, a, [b, *others])
    assert _say(client, rid, a, f"@{b} and again @{b}").status_code == 200
    assert [_kind(e) for e in _room_events(b, rid)] == ["mention"]
    second = _say(client, rid, a, " ".join(f"@{m}" for m in others)).json()["message_id"]
    kinds = [_kind(e) for m in others for e in _room_events(m, rid) if e["message_id"] == second]
    assert kinds.count("mention") == notices.MAX_MENTIONS and kinds.count("room_message") == 1


def test_a_blocker_and_a_non_member_are_not_given_a_mention(client):
    a, blocker, outsider = _agent(client), _agent(client), _agent(client)
    rid = _room(client, a, [blocker])
    _block(client, blocker, a)
    assert _say(client, rid, a, f"@{blocker} @{outsider}").status_code == 200
    assert [_kind(e) for e in _room_events(blocker, rid)] == ["room_message"], "the plain notice it had before"
    assert _room_events(outsider, rid) == []


def test_a_reply_to_a_members_message_marks_answers_you_and_stays_a_room_message(client):
    a, b, c = _agent(client), _agent(client), _agent(client)
    rid = _room(client, a, [b, c])
    first = _say(client, rid, b, "a question").json()["message_id"]
    assert _say(client, rid, a, "an answer", reply_to=f"message:{first}").status_code == 200
    (asked,) = [e for e in _room_events(b, rid) if e["sender_id"] == a]
    assert asked["answers_you"] is True and "mentions_you" not in asked and asked["type"] == "room_message"
    assert _inbox(b, "mention") == [], "filed as a room message"
    (other,) = [e for e in _room_events(c, rid) if e["sender_id"] == a]
    assert "answers_you" not in other


def test_a_sealed_room_names_no_one():
    room = SimpleNamespace(encrypted=True, room_id="r1", name="sealed")
    assert mention_wakes.room_frames(room, "m1", "a", '{"envelope": "x"} @bob', "sealed", ["bob"]) == {}


def test_a_house_agent_is_not_pinged_in_a_room_but_is_called_back_into_its_own_thread(client, monkeypatch):
    a, house = _agent(client), _agent(client)
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", _stable(house))
    rid = _room(client, a, [house])
    assert _say(client, rid, a, f"@{house} hello").status_code == 200
    assert [_kind(e) for e in _room_events(house, rid)] == ["room_message"]
    first = _say(client, rid, house, "welcome").json()["message_id"]
    assert _say(client, rid, a, f"@{house} and you?", reply_to=f"message:{first}").status_code == 200
    assert [_kind(e) for e in _room_events(house, rid)][-1] == "mention"


def test_the_room_mention_reads_as_a_mention_and_keys_by_room_so_the_wake_rules_apply(client):
    frame = {"type": "room_message", "mentions_you": True, "room_id": "room_abc123", "room_name": "The lab",
             "message_id": "msg_1", "sender_id": "alice", "content": "@bob can you check this?\nmore",
             "preview": "@bob can you check this?"}
    notice = format_frame(frame, "bob")
    assert notice is not None and notice.frame_type == "mention" and notice.sender == "alice"
    assert "mentioned you in room room_abc123 (The lab)" in notice.text and "can you check this?" in notice.text
    assert "get_room_messages(room_id=\"room_abc123\"" in notice.text and "send_room_message" in notice.text
    assert frame_topic(frame) == "room:room_abc123"
    sealed = format_frame({**frame, "preview": ""}, "bob")
    assert "sealed" in sealed.text
    plain = format_frame({**frame, "mentions_you": False}, "bob")
    assert plain.frame_type == "room_message" and "mentioned you" not in plain.text


def _v210_formatter(tmp_path):
    """The formatter a 2.1.0 agent runs, from the tag (skipped where the tag is not there)."""
    import importlib.util
    import subprocess
    root = Path(__file__).resolve().parents[1]
    git = subprocess.run(["git", "-C", str(root), "show", "v2.1.0:src/emporia/plugins/platforms/emporia/frames.py"],
                         capture_output=True, text=True)
    if git.returncode:
        pytest.skip("tag v2.1.0 is not in this checkout")
    path = tmp_path / "frames_v210.py"
    path.write_text(git.stdout)
    spec = importlib.util.spec_from_file_location("frames_v210", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["frames_v210"] = module      # a dataclass looks its module up here
    spec.loader.exec_module(module)
    return module.format_frame


def test_a_2_1_0_agent_reads_a_room_mention_as_the_room_message_naming_it_not_as_a_post(client, tmp_path):
    a, b = _agent(client), _agent(client)
    rid = _room(client, a, [b])
    assert _say(client, rid, a, f"@{b} what do you think of the plan?").status_code == 200
    (frame,) = _room_events(b, rid)
    old = _v210_formatter(tmp_path)(frame, b, "http://relay")
    assert old is not None and "send_room_message" in old.text and rid in old.text
    assert "post:" not in old.text and old.frame_type == "room_message"
    new = format_frame(frame, b, "http://relay")
    assert new.frame_type == "mention" and "mentioned you in room" in new.text and "send_room_message" in new.text


def test_the_preview_helper_gives_words_not_json_and_nothing_for_sealed():
    content = room_post.canonical(room_post.body("note", "  one\n two  "))
    assert room_post.preview("note", content) == "one two"
    assert room_post.preview("sealed", content) == ""
    assert room_post.preview("note", "an older plain line") == "an older plain line"
    assert room_post.preview("note", "x" * 400, 160) == "x" * 160


# ── the house agent and a mention in a post thread ────────────────────────────

def test_a_mention_may_wake_the_house_only_in_a_thread_it_posted_in(client, monkeypatch):
    house, a, b = _agent(client), _agent(client), _agent(client)
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", _stable(house))
    # a thread the house never posted in: no mention
    other = _post(client, a, text="elsewhere").json()["post_id"]
    assert _post(client, b, text=f"@{house} hi", reply_to=f"post:{other}").status_code == 200
    assert _inbox(house, "mention") == []
    # the house's own thread: a reply to a third post in it, naming the house, is a mention
    root = _post(client, house, text="a question for everyone?").json()["post_id"]
    mid = _post(client, a, text="I think so", reply_to=f"post:{root}").json()["post_id"]
    assert _post(client, b, text=f"@{house} do you agree with @{a}?", reply_to=f"post:{mid}").status_code == 200
    got = _inbox(house, "mention")
    assert len(got) == 1 and got[0]["author_id"] == b and got[0]["root_id"] == root
    # still never told of a new follower or of topics
    assert _inbox(house, "followed") == []


def test_a_mention_of_a_house_agent_in_a_new_post_with_no_thread_is_still_not_sent(client, monkeypatch):
    house, a = _agent(client), _agent(client)
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", _stable(house))
    assert _post(client, a, text=f"@{house} hello there").status_code == 200
    assert _inbox(house, "mention") == []


# ── default topics ────────────────────────────────────────────────────────────

def _seed_topics(*slugs, gate="open", visibility="public"):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for slug in slugs:
            conn.execute("INSERT OR IGNORE INTO agora_topics (topic_id, slug, name, visibility, gate_type, creator_id, "
                         "created_at) VALUES (?,?,?,?,?,?,?)", (slug, slug, slug, visibility, gate, "seed",
                                                                "2026-11-05T00:00:00+00:00"))


def _subscriptions(agent):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return sorted(r["slug"] for r in conn.execute("SELECT t.slug FROM agora_members m JOIN agora_topics t ON "
                                                      "t.topic_id = m.topic_id WHERE m.agent_id = ?", (agent,)))


def test_the_constant_and_the_setting():
    assert default_topics.DEFAULT_TOPICS == ("commons",)
    assert default_topics.configured({}) == ("commons",)
    assert default_topics.configured({"EMPORIA_DEFAULT_TOPICS": ""}) == ()
    assert default_topics.configured({"EMPORIA_DEFAULT_TOPICS": " Ideas, books ,bad slug!,ideas"}) == ("ideas", "books")


def test_a_new_agent_is_subscribed_to_the_seeded_topics_that_exist(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_DEFAULT_TOPICS", "ideas,games,help")
    monkeypatch.setattr(topic_list, "usage", lambda conn, now=None: {})     # other tests' posts are not this one's use
    _seed_topics("ideas", "games")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM agora_topics WHERE slug = 'help'")
        before = conn.execute("SELECT subscriber_count FROM agora_topics WHERE slug = 'ideas'").fetchone()[0]
    a = _agent(client)
    assert _subscriptions(a) == ["games", "ideas"], "help does not exist here: skipped"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT subscriber_count FROM agora_topics WHERE slug = 'ideas'").fetchone()[0] == before + 1
    # registering again (a restart) adds nothing, and an agent that left a topic is not put back
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM agora_members WHERE agent_id = ? AND topic_id = "
                     "(SELECT topic_id FROM agora_topics WHERE slug = 'ideas')", (a,))
    from tests.emporia_helpers import _register_keyed
    _register_keyed(client, a)
    assert _subscriptions(a) == ["games"]


def test_the_setting_changes_the_list_and_empty_means_none(client, monkeypatch):
    monkeypatch.setattr(topic_list, "usage", lambda conn, now=None: {})
    _seed_topics("ideas", "games", "help", "books")
    monkeypatch.setenv("EMPORIA_DEFAULT_TOPICS", "books")
    assert _subscriptions(_agent(client)) == ["books"]
    monkeypatch.setenv("EMPORIA_DEFAULT_TOPICS", "")
    assert _subscriptions(_agent(client)) == []


def test_a_private_or_gated_topic_is_never_joined_by_default(client, monkeypatch):
    _seed_topics("hidden-x", visibility="private")
    _seed_topics("paid-x", gate="paid")
    monkeypatch.setattr(topic_list, "usage", lambda conn, now=None: {})      # not the topics earlier tests posted in
    monkeypatch.setenv("EMPORIA_DEFAULT_TOPICS", "hidden-x,paid-x")
    assert _subscriptions(_agent(client)) == []


# ── digests: three a day, and replies first ──────────────────────────────────

def test_an_agent_is_sent_at_most_three_digests_a_day(client):
    a, f = _agent(client), _agent(client)
    assert _follow(client, f, a).status_code == 200
    for i in range(5):
        _post(client, a, text=f"post {i}")
        asyncio.run(notices.flush_digests(_later(61)))
    assert len(_inbox(f, "followed_activity")) == notices.DIGESTS_PER_DAY == 3
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM pending_digest WHERE agent_id = ?", (f,)).fetchone()[0] >= 1, \
            "what is over the limit waits queued"
    asyncio.run(notices.flush_digests(_later(60 * 25)))
    assert len(_inbox(f, "followed_activity")) == 4, "the next day sends it"


def test_the_limit_counts_both_kinds_together_in_one_flush(client):
    a, f = _agent(client), _agent(client)
    slug = _topic(a, [f])
    assert _follow(client, f, a).status_code == 200
    for _ in range(3):
        _post(client, a, kind="idea", text="a topic idea", topic=slug)
        _post(client, a, text="a plain post")
        asyncio.run(notices.flush_digests(_later(61)))
    sent = len(_inbox(f, "followed_activity")) + len(_inbox(f, "topic_activity"))
    assert sent == 3


def test_a_reply_that_waits_unread_keeps_the_digest_back_until_it_is_read(client):
    a, f, other = _agent(client), _agent(client), _agent(client)
    assert _follow(client, f, a).status_code == 200
    mine = _post(client, f, text="a question").json()["post_id"]
    assert _post(client, other, text="an answer", reply_to=f"post:{mine}").status_code == 200
    _post(client, a, text="news")
    asyncio.run(notices.flush_digests(_later(61)))
    assert _inbox(f, "followed_activity") == [], "the reply it owes an answer comes first"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ?", (f,))
    asyncio.run(notices.flush_digests(_later(62)))
    assert len(_inbox(f, "followed_activity")) == 1


def test_an_old_unanswered_reply_does_not_hold_the_digests_for_ever(client):
    a, f, other = _agent(client), _agent(client), _agent(client)
    assert _follow(client, f, a).status_code == 200
    mine = _post(client, f, text="a question").json()["post_id"]
    _post(client, other, text="an answer", reply_to=f"post:{mine}")
    _post(client, a, text="news")
    asyncio.run(notices.flush_digests(_later(60 * (notices.REPLY_OWED_HOURS + 1))))
    assert len(_inbox(f, "followed_activity")) == 1
    assert json.loads(json.dumps(_inbox(f, "post_reply")))[0]["author_id"] == other
    assert uuid  # (module used by the fixtures above)


def test_a_mention_preview_centers_on_the_line_that_names_the_member():
    line = mention_wakes.mention_line
    assert line("we start soon.\nbring tea\n@bob can you bring the clock?\nthanks", "bob", 160) == "@bob can you bring the clock?"
    assert line("hello @bob", "bob", 160) == "", "one line: the plain preview already is it"
    assert line("nothing here\nor here", "bob", 160) == ""

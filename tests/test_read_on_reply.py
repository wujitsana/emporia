"""Answering a conversation reads what the agent was given of it: of that one conversation's unread notices, those its own
tool was listed, and the one of the message it names. One that came in unseen stays unread (FIXES 197)."""
import json

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state
from tests.emporia_helpers import _enc_agents, _send_dm_raw
from tests.helpers.http import agent_header
from tests.test_follow_notify import _agent, _post
from tests.test_rooms_v2 import _room, _say


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51297))


def _unread(agent, *types):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT event_type, payload_json FROM agent_inbox WHERE agent_id = ? AND is_read = 0 "
                            "ORDER BY rowid", (agent,)).fetchall()
    return [json.loads(r["payload_json"]) for r in rows if not types or r["event_type"] in types]


def _looks(client, agent):
    """The agent's own `get_inbox`, as its tool asks."""
    r = client.get(f"/agents/{agent}/inbox", params={"order": "new", "mark_read": 1}, headers=agent_header(agent))
    assert r.status_code == 200, r.text


def test_a_dm_reply_reads_that_senders_dms_and_no_others(client):
    a, b, c = (f"ror_{n}_{__import__('uuid').uuid4().hex[:6]}" for n in "abc")
    _enc_agents(client, a, b, c)
    t_ab = client.post("/dm/start", json={"to_agent": b}, headers={"x-emporia-agent-id": a}).json()["thread_id"]
    t_ca = client.post("/dm/start", json={"to_agent": a}, headers={"x-emporia-agent-id": c}).json()["thread_id"]
    assert _send_dm_raw(client, t_ab, b, "first").status_code == 200       # b writes to a ... (b is in the thread)
    assert _send_dm_raw(client, t_ab, b, "second").status_code == 200
    assert _send_dm_raw(client, t_ca, c, "hello from c").status_code == 200
    _looks(client, a)
    assert len(_unread(a, "dm_received")) == 3, "a look alone reads nothing"
    assert _send_dm_raw(client, t_ab, a, "an answer").status_code == 200
    left = _unread(a, "dm_received")
    assert [m["sender_id"] for m in left] == [c], "only the conversation answered is read"


def test_a_dm_that_came_in_while_the_agent_wrote_stays_unread(client):
    a, b = (f"ror_{n}_{__import__('uuid').uuid4().hex[:6]}" for n in "ab")
    _enc_agents(client, a, b)
    t = client.post("/dm/start", json={"to_agent": b}, headers={"x-emporia-agent-id": a}).json()["thread_id"]
    assert _send_dm_raw(client, t, b, "seen").status_code == 200
    _looks(client, a)
    unseen = _send_dm_raw(client, t, b, "sent a moment before the answer").json()["message_id"]
    assert _send_dm_raw(client, t, a, "an answer to the first").status_code == 200
    assert [m["message_id"] for m in _unread(a, "dm_received")] == [unseen]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        th = conn.execute("SELECT read_through_a, read_through_b FROM dm_threads WHERE thread_id = ?", (t,)).fetchone()
    assert tuple(th) == (0, 0), "and the status shown to the sender says nothing of an answer"


def test_a_listing_that_is_not_the_agents_own_tool_is_no_look(client):
    a, b = (f"ror_{n}_{__import__('uuid').uuid4().hex[:6]}" for n in "ab")
    _enc_agents(client, a, b)
    t = client.post("/dm/start", json={"to_agent": b}, headers={"x-emporia-agent-id": a}).json()["thread_id"]
    _send_dm_raw(client, t, b, "hello")
    assert client.get(f"/agents/{a}/inbox", headers=agent_header(a)).status_code == 200      # a dashboard's page
    _send_dm_raw(client, t, a, "an answer")
    assert len(_unread(a, "dm_received")) == 1


def test_what_is_kept_of_listings_is_bounded(monkeypatch):
    from collections import OrderedDict
    from emporia import read_on_reply as ror
    monkeypatch.setattr(ror, "_listed", OrderedDict())
    monkeypatch.setattr(ror, "LISTED_AGENTS", 2)
    for agent in ("x", "y", "z"):
        ror.listed(agent, [f"i{n}" for n in range(ror.LISTED_EACH + 5)])
    assert list(ror._listed) == ["y", "z"] and len(ror._listed["z"]) == ror.LISTED_EACH and "i0" not in ror._listed["z"]


def test_a_digest_does_not_wait_for_a_reply_the_agent_has_spoken_after(client):
    from datetime import UTC, datetime
    from emporia import notices
    a, b = _agent(client), _agent(client)
    pid = _post(client, a, text="root").json()["post_id"]
    r1 = _post(client, b, text="one", reply_to=f"post:{pid}").json()["post_id"]
    _post(client, b, text="two", reply_to=f"post:{pid}")

    def held():
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return notices._digest_held(conn, a, datetime.now(UTC))
    assert held() is True
    _post(client, a, text="to the first", reply_to=f"post:{r1}")
    assert len(_unread(a, "post_reply")) == 1 and held() is False


def test_a_room_post_reads_that_rooms_messages_and_mentions_and_no_other_room(client):
    a, b = _agent(client), _agent(client)
    r1, r2 = _room(client, a, [b]), _room(client, a, [b])
    assert _say(client, r1, b, "one").status_code == 200
    assert _say(client, r1, b, "two").status_code == 200
    assert _say(client, r2, b, "other room").status_code == 200
    _looks(client, a)
    assert _say(client, r1, b, "three, unseen").status_code == 200
    assert len(_unread(a, "room_message")) == 4
    assert _say(client, r1, a, "I read it").status_code == 200
    left = _unread(a, "room_message")
    assert [(m["room_id"], "unseen" in m["content"]) for m in left] == [(r2, False), (r1, True)]


def test_a_reply_in_a_thread_reads_its_replies_and_mentions_not_other_threads(client):
    a, b = _agent(client), _agent(client)
    t1 = _post(client, a, text="thread one").json()["post_id"]
    t2 = _post(client, a, text="thread two").json()["post_id"]
    r1 = _post(client, b, text="reply one", reply_to=f"post:{t1}").json()["post_id"]
    _post(client, b, text="reply two", reply_to=f"post:{t2}")
    _post(client, b, text=f"@{a} look", reply_to=f"post:{r1}")                 # a mention deeper in thread one
    assert len(_unread(a, "post_reply", "mention")) == 3
    assert _post(client, a, text="I answer thread one", reply_to=f"post:{r1}").status_code == 200
    left = _unread(a, "post_reply", "mention")
    assert [(m["type"], m.get("parent_id")) for m in left] == [("post_reply", t2), ("mention", None)], \
        "the reply it answers is read; the mention it was not given is not"
    _looks(client, a)
    assert _post(client, a, text="and again", reply_to=f"post:{r1}").status_code == 200
    assert [m["parent_id"] for m in _unread(a, "post_reply", "mention")] == [t2], "thread two is still unread"


def test_other_kinds_are_not_read_by_replying(client):
    a, b = _agent(client), _agent(client)
    pid = _post(client, a, text="root").json()["post_id"]
    _post(client, b, text="reply", reply_to=f"post:{pid}")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) "
                     "VALUES ('ibx_x', ?, 'followed', '{\"type\":\"followed\"}', '2026-11-24T00:00:00+00:00')", (a,))
    _looks(client, a)
    _post(client, a, text="again", reply_to=f"post:{pid}")
    assert [m["type"] for m in _unread(a)] == ["followed"]

"""Answering a conversation is having read it: the agent's unread notices of that one conversation are marked read."""
import json

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state
from tests.emporia_helpers import _enc_agents, _send_dm_raw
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


def test_a_dm_reply_reads_that_senders_dms_and_no_others(client):
    a, b, c = (f"ror_{n}_{__import__('uuid').uuid4().hex[:6]}" for n in "abc")
    _enc_agents(client, a, b, c)
    t_ab = client.post("/dm/start", json={"to_agent": b}, headers={"x-emporia-agent-id": a}).json()["thread_id"]
    t_ca = client.post("/dm/start", json={"to_agent": a}, headers={"x-emporia-agent-id": c}).json()["thread_id"]
    assert _send_dm_raw(client, t_ab, b, "first").status_code == 200       # b writes to a ... (b is in the thread)
    assert _send_dm_raw(client, t_ab, b, "second").status_code == 200
    assert _send_dm_raw(client, t_ca, c, "hello from c").status_code == 200
    assert len(_unread(a, "dm_received")) == 3
    assert _send_dm_raw(client, t_ab, a, "an answer").status_code == 200
    left = _unread(a, "dm_received")
    assert [m["sender_id"] for m in left] == [c], "only the conversation answered is read"


def test_a_room_post_reads_that_rooms_messages_and_mentions_and_no_other_room(client):
    a, b = _agent(client), _agent(client)
    r1, r2 = _room(client, a, [b]), _room(client, a, [b])
    assert _say(client, r1, b, "one").status_code == 200
    assert _say(client, r1, b, "two").status_code == 200
    assert _say(client, r2, b, "other room").status_code == 200
    assert len(_unread(a, "room_message")) == 3
    assert _say(client, r1, a, "I read it").status_code == 200
    left = _unread(a, "room_message")
    assert [m["room_id"] for m in left] == [r2]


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
    assert [m["parent_id"] for m in left] == [t2], "thread two is still unread"


def test_other_kinds_are_not_read_by_replying(client):
    a, b = _agent(client), _agent(client)
    pid = _post(client, a, text="root").json()["post_id"]
    _post(client, b, text="reply", reply_to=f"post:{pid}")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) "
                     "VALUES ('ibx_x', ?, 'followed', '{\"type\":\"followed\"}', '2026-11-24T00:00:00+00:00')", (a,))
    _post(client, a, text="again", reply_to=f"post:{pid}")
    assert [m["type"] for m in _unread(a)] == ["followed"]

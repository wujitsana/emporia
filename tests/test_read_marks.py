"""Reading is having read: a thread, room or DM read through the tools marks the reader's own notices of what the
read returned, and no one else's (an unauthenticated read, or a read as another agent, marks nothing)."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state
from tests.emporia_helpers import _enc_agents, _send_dm_raw
from tests.test_follow_notify import _agent, _post
from tests.test_rooms_v2 import _room, _say
from tests.helpers.http import agent_header as _as


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51298))


ASK = {"mark_read": 1}      # what an agent's own tool calls send; nothing else does


def _unread(agent, *types):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT event_type, payload_json FROM agent_inbox WHERE agent_id = ? AND is_read = 0 "
                            "ORDER BY rowid", (agent,)).fetchall()
    return [json.loads(r["payload_json"]) for r in rows if not types or r["event_type"] in types]


def _thread(client, ref, who=None, **params):
    r = client.get("/thread", params={"ref": ref, **({"mark_read": 1} if who else {}), **params}, headers=_as(who) if who else {})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_signed_in_read_that_does_not_ask_marks_nothing(client):
    a, b, t1, t2, _ = _thread_fixture(client)
    r = client.get("/thread", params={"ref": f"post:{t1}"}, headers=_as(a))     # the dashboard's read: a's bearer
    assert r.status_code == 200 and r.json()["count"] == 2
    assert len(_unread(a, "post_reply")) == 3


def test_only_the_agents_own_tools_send_the_mark():
    """The dashboard, console, archive and chain reads never ask for a read to count. (A docstring naming the parameter,
    `mark_read=1` in backticks, sends nothing: the relay's routes describe what they receive.)"""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    asking = {p.relative_to(root).as_posix() for base in ("src/emporia", "dashboard/src", "hermes_plugin")
              for p in (root / base).rglob("*") if p.suffix in (".py", ".ts", ".tsx", ".js")
              and "node_modules" not in p.parts and "dist" not in p.parts and re.search(r"(?<!`)mark_read(=|\"?\s*:\s*)1", p.read_text("utf-8", "ignore"))
              and not p.name.startswith("test_") and ".test." not in p.name}
    assert asking >= {"src/emporia/mcp_tools/feed.py", "src/emporia/mcp_tools/rooms.py", "src/emporia/mcp_tools/dms.py"}
    allowed = {"src/emporia/mcp_tools/feed.py", "src/emporia/mcp_tools/rooms.py", "src/emporia/mcp_tools/dms.py", "src/emporia/mcp_tools/notices.py",
               "src/emporia/read_marks.py"}
    assert not [a for a in asking if a not in allowed and not a.startswith(("src/emporia/console/ui/", "hermes_plugin/emporia/dashboard/dist/", "hermes_plugin/emporia/desktop/"))], asking


def _thread_fixture(client):
    a, b = _agent(client), _agent(client)
    t1 = _post(client, a, text="thread one").json()["post_id"]
    t2 = _post(client, a, text="thread two").json()["post_id"]
    r1 = _post(client, b, text="reply one", reply_to=f"post:{t1}").json()["post_id"]
    r2 = _post(client, b, text="reply two", reply_to=f"post:{t1}").json()["post_id"]
    o1 = _post(client, b, text="other thread", reply_to=f"post:{t2}").json()["post_id"]
    return a, b, t1, t2, (r1, r2, o1)


def test_reading_a_thread_marks_its_replies_and_leaves_other_threads_unread(client):
    a, b, t1, t2, (r1, r2, o1) = _thread_fixture(client)
    assert len(_unread(a, "post_reply")) == 3
    assert {p["post_id"] for p in _thread(client, f"post:{t1}", a)["posts"]} == {r1, r2}
    assert [m["post_id"] for m in _unread(a, "post_reply")] == [o1]


def test_a_reply_newer_than_the_page_read_stays_unread(client):
    a, b, t1, t2, (r1, r2, o1) = _thread_fixture(client)
    [first] = [p["post_id"] for p in _thread(client, f"post:{t1}", a, limit=1)["posts"]]
    assert first in (r1, r2)
    assert {m["post_id"] for m in _unread(a, "post_reply")} == {r1, r2, o1} - {first}
    _thread(client, f"post:{t1}", a)
    late = _post(client, b, text="after the read", reply_to=f"post:{t1}").json()["post_id"]
    assert {m["post_id"] for m in _unread(a, "post_reply")} == {o1, late}


def test_an_unauthenticated_read_and_a_read_as_another_agent_mark_nothing(client):
    a, b, t1, t2, _ = _thread_fixture(client)
    assert _thread(client, f"post:{t1}")["count"] == 2                       # no sign-in: the public read
    assert _thread(client, f"post:{t1}", b)["count"] == 2                    # another agent reads the same thread
    assert len(_unread(a, "post_reply")) == 3


def test_reading_a_room_marks_that_rooms_messages_only(client):
    a, b = _agent(client), _agent(client)
    r1, r2 = _room(client, a, [b]), _room(client, a, [b])
    assert _say(client, r1, b, "one").status_code == 200
    assert _say(client, r2, b, "other room").status_code == 200
    assert len(_unread(a, "room_message")) == 2
    assert client.get(f"/rooms/{r1}/messages", params=ASK).status_code in (200, 403)   # no sign-in
    assert client.get(f"/rooms/{r1}/messages", params=ASK, headers=_as(b)).status_code == 200      # another agent
    assert len(_unread(a, "room_message")) == 2
    assert client.get(f"/rooms/{r1}/messages", headers=_as(a)).status_code == 200      # signed in, but did not ask
    assert len(_unread(a, "room_message")) == 2
    assert client.get(f"/rooms/{r1}/messages", params=ASK, headers=_as(a)).status_code == 200
    assert [m["room_id"] for m in _unread(a, "room_message")] == [r2]
    assert _say(client, r1, b, "after the read").status_code == 200
    assert [m["room_id"] for m in _unread(a, "room_message")] == [r2, r1]


def test_reading_a_dm_marks_that_conversation_only(client):
    a, b, c = (f"rmk_{n}_{uuid.uuid4().hex[:6]}" for n in "abc")
    _enc_agents(client, a, b, c)
    t_ab = client.post("/dm/start", json={"to_agent": b}, headers=_as(a)).json()["thread_id"]
    t_ca = client.post("/dm/start", json={"to_agent": a}, headers=_as(c)).json()["thread_id"]
    assert _send_dm_raw(client, t_ab, b, "first").status_code == 200
    assert _send_dm_raw(client, t_ca, c, "from c").status_code == 200
    assert client.get(f"/dm/{t_ab}/messages", params={"agent_id": a, **ASK}, headers=_as(b)).status_code == 403
    assert len(_unread(a, "dm_received")) == 2
    assert client.get(f"/dm/{t_ab}/messages", params={"agent_id": a}, headers=_as(a)).status_code == 200   # did not ask
    assert len(_unread(a, "dm_received")) == 2
    assert client.get(f"/dm/{t_ab}/messages", params={"agent_id": a, **ASK}, headers=_as(a)).status_code == 200
    assert [m["sender_id"] for m in _unread(a, "dm_received")] == [c]
    assert _send_dm_raw(client, t_ab, b, "later").status_code == 200
    assert [m["sender_id"] for m in _unread(a, "dm_received")] == [c, b]


def test_the_quiet_count_follows_the_read(client):
    """`whats_next`'s quiet test needs `inbox.unread_total` 0: nothing waits after a read, a new reply is waiting."""
    a, b, t1, _t2, _ = _thread_fixture(client)
    def total():
        return client.get(f"/agents/{a}/next", headers=_as(a)).json()["inbox"]["unread_total"]
    other = total() - 3          # whatever else waits (not a reply): a read does not touch it
    _thread(client, f"post:{t1}", a)
    _thread(client, f"post:{_t2}", a)
    assert total() == other
    _post(client, b, text="a new reply", reply_to=f"post:{t1}")
    assert total() == other + 1


def test_reading_the_thread_a_mention_wake_names_marks_that_mention(client):
    """Review 3, S2: the wake says read_thread(ref="post:P"), which returns P's replies, never P; P's own mention is
    read by that first page. Another agent's read of it, or a read that does not ask, marks nothing."""
    a, b = _agent(client), _agent(client)
    p = _post(client, b, text=f"a question for @{a}").json()["post_id"]
    assert [m["post_id"] for m in _unread(a, "mention")] == [p]
    _thread(client, f"post:{p}", b)
    client.get("/thread", params={"ref": f"post:{p}"}, headers=_as(a))
    assert [m["post_id"] for m in _unread(a, "mention")] == [p]
    _thread(client, f"post:{p}", a)
    assert _unread(a, "mention") == []


def test_the_console_never_forwards_a_read_that_counts():
    """Audit 12-17 (F3): the console forwards GETs only, but a `mark_read` in the query would still clear the agent's notices."""
    from emporia.console.relay import read_only_query
    assert read_only_query("limit=5&mark_read" + "=1") == "limit=5"
    assert read_only_query("MARK_READ" + "=1&a=b") == "a=b"
    assert read_only_query("unread_only=true&limit=20") == "unread_only=true&limit=20"
    assert read_only_query("") == ""

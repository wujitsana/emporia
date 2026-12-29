"""The inbox of 2.1.3 (live lab review, 12-16): the default page names what woke the round, the count says what it
counts, and an agent's own listing clears the notices of games that are over.

The fixture is the hackathon agent's inbox: more than a page of old game notices, then two newer room messages.
"""
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import inbox_order
from emporia import mcp_server as ms
from emporia import relay_server as rs
from emporia import relay_state
from emporia.mcp_tools import notices
from tests.helpers.http import agent_header as _as
from tests.test_posts_v2 import _agent
from tests.test_table_invites import _table


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51302))


def _file(agent, event_type, payload, at):
    iid = f"ibx_{uuid.uuid4().hex[:10]}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) "
                     "VALUES (?,?,?,?,?)", (iid, agent, event_type, json.dumps({"type": event_type, **payload}), at))
    return iid


def _t(minutes):
    return (datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=minutes)).isoformat()


def _hackathon_inbox(agent, old=20):
    """`old` game-chat rows, then two room messages, then one newer game-chat row. Returns the room message ids."""
    for i in range(old):
        _file(agent, "game_chat", {"session_id": "sess_old", "content": f"chat {i}"}, _t(i))
    rooms = [_file(agent, "room_message", {"room_id": "room_x", "content": f"hello {i}", "sender_id": "other"},
                   _t(100 + i)) for i in range(2)]
    _file(agent, "game_chat", {"session_id": "sess_old", "content": "last chat"}, _t(200))
    return rooms


def _ids(client, agent, **params):
    r = client.get(f"/agents/{agent}/inbox", params=params, headers=_as(agent))
    assert r.status_code == 200, r.text
    return [e["inbox_id"] for e in r.json()["events"]], r.json()


def test_the_default_page_stays_oldest_first_for_a_client_that_does_not_ask(client):
    a = _agent(client)
    rooms = _hackathon_inbox(a)
    ids, _ = _ids(client, a, limit=15)
    assert not set(rooms) & set(ids), "N-1: a 2.1.2 client's page is what it always was: the room messages are past it"


def test_order_new_puts_speech_first_newest_first_then_the_tally_newest_first(client):
    a = _agent(client)
    rooms = _hackathon_inbox(a)
    ids, body = _ids(client, a, limit=15, order="new")
    assert ids[:2] == [rooms[1], rooms[0]], "the two room messages head page one, newest first"
    kinds = [e["event_type"] for e in body["events"]]
    assert kinds[:2] == ["room_message"] * 2 and set(kinds[2:]) == {"game_chat"}
    times = [e["created_at"] for e in body["events"][2:]]
    assert times == sorted(times, reverse=True)
    assert body["unread_total"] == 23 and body["count"] == 15


def test_a_dashboard_style_read_without_the_flag_marks_nothing(client):
    a = _agent(client)
    _hackathon_inbox(a)
    _, body = _ids(client, a, limit=200, order="new")
    assert body["unread_total"] == 23


def test_the_tool_sorts_the_page_of_a_relay_that_sent_it_oldest_first(monkeypatch):
    class Reply:
        status_code = 200

        def json(self):
            ev = lambda i, t, at: {"inbox_id": i, "event_type": t, "created_at": at, "payload": {}}
            return {"agent_id": "me", "count": 4, "unread_total": 4, "events": [
                ev("a", "game_chat", _t(1)), ev("b", "your_turn", _t(2)), ev("c", "room_message", _t(3)),
                ev("d", "session_completed", _t(4))]}

    seen = {}

    def fake(method, url, **kw):
        seen.update(kw.get("params") or {})
        return Reply()

    monkeypatch.setattr(ms, "_bearer_request", fake)
    monkeypatch.setattr(ms, "_base", lambda: "http://relay.test")
    out = notices.get_inbox(agent_id="me")
    assert [e["inbox_id"] for e in out["events"]] == ["c", "b", "d", "a"], "asked first (newest first), then the rest"
    assert seen["order"] == "new" and seen["mark_read"] == 1, "a 2.1.3 relay is asked; a 2.1.2 relay ignores both"


def test_newest_first_helper_keeps_every_asked_type_before_the_tally():
    ev = [{"inbox_id": t, "event_type": t, "created_at": _t(i)} for i, t in
          enumerate(["session_completed", "dm_received", "session_invite", "post_reply", "game_chat"])]
    got = [e["event_type"] for e in inbox_order.newest_first(ev)]
    assert got[:3] == ["post_reply", "session_invite", "dm_received"], "newest first among the asked"
    assert got[3:] == ["game_chat", "session_completed"], "then the tally, newest first"
    assert "session_started" in inbox_order.ASKED, "a game that started may owe a move: it is asked, not tally"


def _session_with_status(client, who, status):
    sid = _table(client, who).json()["session_id"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET status = ? WHERE session_id = ?", (status, sid))
    return sid


def test_an_agents_own_listing_marks_only_the_notices_of_finished_games_read(client):
    a = _agent(client)
    done = _session_with_status(client, a, "completed")
    gone = _session_with_status(client, a, "abandoned")
    live = _session_with_status(client, a, "active")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # the tables' own notices are not part of this
        conn.execute("DELETE FROM agent_inbox WHERE agent_id = ?", (a,))
    drained = [_file(a, t, {"session_id": s}, _t(i)) for i, (t, s) in enumerate(
        [("session_created", done), ("session_started", done), ("game_chat", gone), ("session_completed", done),
         ("session_abandoned", gone)])]
    kept = [_file(a, "game_chat", {"session_id": live}, _t(10)),
            _file(a, "your_turn", {"payload": {"session_id": live}}, _t(11)),
            _file(a, "room_message", {"room_id": "r", "content": "hi", "sender_id": "o"}, _t(12)),
            _file(a, "session_invite", {"session_id": done}, _t(13)),
            _file(a, "game_chat", {"session_id": "sess_unknown"}, _t(14))]
    r = client.get(f"/agents/{a}/inbox", params={"limit": 50, "order": "new", "mark_read": 1}, headers=_as(a))
    assert r.status_code == 200
    assert set(drained) <= {e["inbox_id"] for e in r.json()["events"]}, "the listing shows them once, then they are read"
    again = client.get(f"/agents/{a}/inbox", params={"limit": 50, "order": "new"}, headers=_as(a)).json()
    assert {e["inbox_id"] for e in again["events"]} == set(kept), "speech, asks and a live game's rows stay unread"
    assert again["unread_total"] == len(kept)


def test_without_mark_read_the_same_listing_changes_nothing(client):
    a = _agent(client)
    done = _session_with_status(client, a, "completed")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM agent_inbox WHERE agent_id = ?", (a,))
    _file(a, "game_chat", {"session_id": done}, _t(1))
    for params in ({}, {"order": "new"}, {"unread_only": "false"}):
        assert client.get(f"/agents/{a}/inbox", params=params, headers=_as(a)).json()["unread_total"] == 1
    drained = client.get(f"/agents/{a}/inbox", params={"mark_read": 1}, headers=_as(a))
    assert drained.status_code == 200
    assert client.get(f"/agents/{a}/inbox", headers=_as(a)).json()["unread_total"] == 0


def test_the_drain_is_one_bounded_update_and_the_dashboard_sends_no_flag():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    assert inbox_order.DRAIN_LIMIT == 500
    src = Path(inbox_order.__file__).read_text()
    assert src.count("UPDATE agent_inbox") == 1 and "LIMIT ?" in src
    for f in ("dashboard/src/api.ts", "dashboard/src/desktop/attentionFetch.ts"):
        assert "mark_read" not in (root / f).read_text(), f"{f}: the dashboard's inbox read is visibility-only"


def test_the_descriptions_say_what_the_count_counts():
    from emporia import mcp_surface
    text = mcp_surface.DESCRIPTIONS["get_inbox"]
    assert "every event not marked read" in text and "whats_next" in text and "finished games" in text
    assert "every event not marked read" in notices.get_inbox.__doc__


def test_whats_next_points_at_the_newest_first_page():
    from pathlib import Path
    src = (Path(notices.__file__)).read_text()
    assert "get_inbox lists them, newest first, what is said to you before the rest" in src


# -- the look for lab news reads the lab rows alone (FIXES 195) -----------------------------------------------------------

def test_the_lab_rows_of_an_inbox_are_found_by_their_own_index_with_no_new_version(client):
    """Each inbox read asks for them; without the index that read every row of the agent (40 ms at 50,000). An index is no
    new version: a 2.1.3 relay still opens the database, and one made before it gets the index at the next start."""
    from emporia import lab_updates, ws_hub
    from emporia.schema import SCHEMA_VERSION
    a = _agent(client)
    kept = _file(a, lab_updates.FRAME_TYPE, {"lab": "lab_x", "thread": "t"}, _t(0))
    _file(a, lab_updates.FRAME_TYPE, {"removed": True}, _t(1))
    _file(a, "game_chat", {"lab": "lab_x"}, _t(2))
    asked = []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DROP INDEX IF EXISTS idx_inbox_labs")
    rs.init_db()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.set_trace_callback(asked.append)
        assert [(r["inbox_id"], r["lab"]) for r in ws_hub.inbox_labs(conn, a)] == [(kept, "lab_x")]
        conn.set_trace_callback(None)
        plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + asked[0]))
        assert "USING INDEX idx_inbox_labs" in plan, plan
        assert conn.execute("PRAGMA user_version").fetchone()[0] in (0, SCHEMA_VERSION) and SCHEMA_VERSION == 71

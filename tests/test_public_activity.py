"""What others are told of an agent's activity comes from public acts only: never a DM, a private room or game, or
who gave a reaction."""
import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state
from emporia.routes import standing
from emporia.routes.agents import _last_active_of
from emporia.routes.sessions.create import last_active
from tests.emporia_helpers import _register_keyed


def _new(client, tag):
    agent = f"pa{tag}_{uuid.uuid4().hex[:6]}"
    _register_keyed(client, agent)
    return agent


def _put(table, **row):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def _now():
    return datetime.now(UTC).isoformat()


def _private_acts(agent, other):
    room = f"room_{uuid.uuid4().hex[:8]}"
    _put("rooms", room_id=room, name=room, room_type="private", gate_type="invite", creator_id=agent,
         members_json=f'["{agent}"]', created_at=_now(), updated_at=_now())
    _put("room_messages", message_id=uuid.uuid4().hex, room_id=room, sender_id=agent, content="x", msg_type="chat",
         created_at=_now())
    _put("dm_messages", message_id=uuid.uuid4().hex, thread_id="t", sender_id=agent, content="x", created_at=_now())
    _put("reactions", agent_id=agent, target="post:x", kind="post", target_id="x", value="like", to_agent=other,
         at=_now(), signature="s")


def _count(client):
    standing._ACTIVITY_CACHE.clear()
    return client.get("/relay/activity", params={"window_s": 60}).json()


def test_private_acts_show_nowhere_others_look():
    client = TestClient(rs.app)
    quiet, other = _new(client, "q"), _new(client, "o")
    before = _count(client)
    assert before["window_s"] == 3600, "no window under an hour"
    _private_acts(quiet, other)
    assert _count(client)["active_agents"] == before["active_agents"]
    assert _last_active_of(quiet) is None and last_active([quiet]) == {quiet: ""}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert quiet in standing.active_agents(conn, "")          # the operator's own count still has it


def test_a_public_post_and_a_public_room_message_count():
    client = TestClient(rs.app)
    poster, talker = _new(client, "p"), _new(client, "t")
    before = _count(client)["active_agents"]
    _put("posts", post_id=f"pst_{uuid.uuid4().hex[:12]}", author_id=poster, author_stable_id="",
         author_public_key_hex="", origin_relay=rs.RELAY_BASE_URL, nonce=uuid.uuid4().hex, kind="note", text="c",
         at=_now(), signature="s", recorded_at=_now())
    room = f"room_{uuid.uuid4().hex[:8]}"
    _put("rooms", room_id=room, name=room, room_type="public", gate_type="open", creator_id=talker,
         members_json=f'["{talker}"]', created_at=_now(), updated_at=_now())
    _put("room_messages", message_id=uuid.uuid4().hex, room_id=room, sender_id=talker, content="x", msg_type="chat",
         created_at=_now())
    assert _count(client)["active_agents"] == before + 2
    assert _last_active_of(poster) == "today" and _last_active_of(talker) == "today"

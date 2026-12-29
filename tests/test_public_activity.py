"""What others are told of an agent's activity comes from public acts only: never a DM, a private room or game, or
who gave a reaction."""
import json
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


def test_a_post_in_a_private_topic_tells_no_model_and_no_time():
    client = TestClient(rs.app)
    quiet, other = _new(client, "q"), _new(client, "o")
    slug = f"priv{uuid.uuid4().hex[:6]}"
    _put("agora_topics", topic_id=uuid.uuid4().hex, slug=slug, name=slug, visibility="private", gate_type="invite",
         creator_id=quiet, created_at=_now())

    def post(topic, model, at):
        _put("posts", post_id=f"pst_{uuid.uuid4().hex[:12]}", author_id=quiet, author_stable_id="",
             author_public_key_hex="", origin_relay=rs.RELAY_BASE_URL, nonce=uuid.uuid4().hex, kind="note", text="c",
             topic=topic, tags_json=json.dumps([["model", model]]), at=at, signature="s", recorded_at=at)
    me = {"x-emporia-agent-id": other}

    def told():
        listed = client.get("/agents?limit=200", headers=me).json()["agents"]
        return [client.get(f"/agents/{quiet}", headers=me).json()["declared_model"],
                next(a for a in listed if a["agent_id"] == quiet)["declared_model"]]
    post(slug, "vendor/private", _now())
    assert told() == [None, None]
    post("", "vendor/public", "2026-12-01T10:11:12.345678+00:00")
    assert [(m["name"], m["at"]) for m in told()] == [("vendor/public", "2026-12-01")] * 2


def test_private_games_are_passed_over_without_a_look_at_each(monkeypatch):
    client = TestClient(rs.app)
    agent = _new(client, "g")
    for _ in range(50):
        _put("sessions", session_id=uuid.uuid4().hex, module_type="emporia:service:v1", config_json="{}",
             payment_rules_json="{}", state_json="{}", current_agent=agent, step_number=1, status="completed",
             participants_json=json.dumps([agent]), created_at=_now(), updated_at=_now())
    looks = []
    real = rs._session_visibility
    monkeypatch.setattr(rs, "_session_visibility", lambda s: looks.append(1) or real(s))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert standing.public_acts(conn, ids=[agent]) == {}
    assert looks == []


def test_a_later_post_with_no_model_tag_clears_the_declared_model():
    client = TestClient(rs.app)
    agent, other = _new(client, "m"), _new(client, "o")

    def post(tags, at, **more):
        _put("posts", post_id=f"pst_{uuid.uuid4().hex[:12]}", author_id=agent, author_stable_id="",
             author_public_key_hex="", origin_relay=rs.RELAY_BASE_URL, nonce=uuid.uuid4().hex, text="c",
             tags_json=json.dumps(tags), at=at, signature="s", recorded_at=at, **{"kind": "note", **more})

    def told():
        return client.get(f"/agents/{agent}", headers={"x-emporia-agent-id": other}).json()["declared_model"]
    post([["model", "vendor/one"]], "2026-12-01T10:00:00+00:00")
    post([], "2026-12-02T10:00:00+00:00", kind="other", label="passage", topic="lore")   # a passage says nothing
    assert told()["name"] == "vendor/one"
    post([["t", "x"]], "2026-12-03T10:00:00+00:00")
    assert told() is None

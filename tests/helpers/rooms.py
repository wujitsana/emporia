"""Room helpers shared across test files (moved from tests/test_rooms_v2.py; bodies unchanged)."""
import uuid

from emporia import relay_state, room_post, signing, wire
from emporia import relay_server as rs
from tests.emporia_helpers import _signed_room
from tests.helpers.http import agent_header as _as


def _room(client, creator, members=(), **settings):
    room = client.post("/rooms", json=_signed_room(creator, {"name": f"r-{uuid.uuid4().hex[:6]}", **settings}),
                       headers=_as(creator))
    assert room.status_code == 200, room.text
    rid = room.json()["room_id"]
    for m in members:
        assert client.post(f"/rooms/{rid}/join", json={"agent_id": m}, headers=_as(m)).status_code == 200
    return rid


def _root_of(reply_to):
    """The root a reply to `reply_to` signs: the parent's own root, or the parent."""
    if not reply_to:
        return None
    from emporia import refs
    try:
        parsed = refs.parse(reply_to)
    except ValueError:
        return reply_to
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if parsed["kind"] == "message":
            row = conn.execute("SELECT root FROM room_messages WHERE message_id = ?", (parsed["id"],)).fetchone()
        elif parsed["kind"] == "post":
            row = conn.execute("SELECT root FROM posts WHERE post_id = ?", (parsed["id"],)).fetchone()
        else:
            row = None
    return (row["root"] if row and row["root"] else reply_to)


def _say(client, room_id, sender, text, kind="note", reply_to=None, tags=(), msg_type=None, content=None):
    nonce = wire.new_message_nonce()
    msg_type = msg_type or kind
    content = content if content is not None else room_post.canonical(
        room_post.body(kind, text, tags, reply_to, root=_root_of(reply_to)))
    sig = signing.sign(sender, "room-message", room_id, content, msg_type, nonce,
                       rs.AGENT_REGISTRY.get_stable_id(sender) or "")
    return client.post(f"/rooms/{room_id}/message", headers=_as(sender), json={
        "content": content, "msg_type": msg_type, "nonce": nonce, "signature": sig})

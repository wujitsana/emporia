"""A room broadcast goes through `broadcast_to_session("room:<id>", ...)`. It must not read a session for it: only a
game's signed-in sockets are re-checked against the session, and then the session is read once per broadcast."""
import asyncio
import uuid

from emporia import relay_server as rs


class _Socket:
    def __init__(self):
        self.got, self.closed = [], None

    async def send_json(self, message):
        self.got.append(message)

    async def close(self, code=1000):
        self.closed = code


def _spy_on_load_session(monkeypatch, answer=None):
    asked = []
    monkeypatch.setattr(rs, "load_session", lambda sid: (asked.append(sid), answer)[1])
    return asked


def _hold(monkeypatch, key, sockets):
    """Register `sockets` ({socket: meta or None}) under `key`, undone after the test."""
    monkeypatch.setitem(rs.ws_connections, key, set(sockets))
    for ws, meta in sockets.items():
        if meta is not None:
            monkeypatch.setitem(rs._ws_auth, ws, meta)


def test_a_room_broadcast_reads_no_session(monkeypatch):
    key = f"room:room_{uuid.uuid4().hex[:8]}"
    member, guest = _Socket(), _Socket()
    # a signed-in socket on a public room (no token kept here, so only the registry shape matters), and an anonymous one
    _hold(monkeypatch, key, {member: {"token": "", "agent": "wr_a", "room_id": None}, guest: None})
    asked = _spy_on_load_session(monkeypatch)
    asyncio.run(rs.broadcast_to_session(key, {"type": "room_message", "n": 1}))
    assert asked == [], "a room is not a session: nothing to load"
    assert member.got == [{"type": "room_message", "n": 1}] and guest.got == member.got
    assert member.closed is None and guest.closed is None


def test_a_private_room_socket_is_still_rechecked_on_a_broadcast(monkeypatch):
    """The guard removes the session read only: token and membership are checked as before."""
    room_id = f"room_{uuid.uuid4().hex[:8]}"
    key = f"room:{room_id}"
    gone = _Socket()
    _hold(monkeypatch, key, {gone: {"token": "", "agent": "wr_not_a_member", "room_id": room_id}})
    asked = _spy_on_load_session(monkeypatch)
    checked = []
    monkeypatch.setattr(rs.rooms_db, "is_member", lambda rid, who, db_path=None: (checked.append((rid, who)), False)[1])
    asyncio.run(rs.broadcast_to_session(key, {"type": "room_message"}))
    assert asked == [] and checked == [(room_id, "wr_not_a_member")]
    assert gone.got == [] and gone.closed == 1008, "not a member of that private room: closed, nothing sent"
    assert gone not in rs._ws_auth


def test_a_game_broadcast_reads_its_session_once_for_all_its_sockets(monkeypatch):
    sid = f"sess_{uuid.uuid4().hex[:8]}"
    one, two = _Socket(), _Socket()
    _hold(monkeypatch, sid, {one: {"token": "", "agent": None, "session_id": sid},
                             two: {"token": "", "agent": None, "session_id": sid}})
    asked = _spy_on_load_session(monkeypatch, answer={"session_id": sid, "participants": [], "config": {}})
    monkeypatch.setattr(rs, "_session_viewer_allowed", lambda s, who: True)
    asyncio.run(rs.broadcast_to_session(sid, {"type": "action"}))
    assert asked == [sid]
    assert one.got == [{"type": "action"}] and two.got == one.got


def test_a_game_with_no_registered_socket_reads_nothing(monkeypatch):
    sid = f"sess_{uuid.uuid4().hex[:8]}"
    asked = _spy_on_load_session(monkeypatch)
    asyncio.run(rs.broadcast_to_session(sid, {"type": "action"}))
    assert asked == []

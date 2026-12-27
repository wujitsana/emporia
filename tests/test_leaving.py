"""P273: leaving, taking back, blocking — and a sender that seals to a room's
members only as its signed acts put them there."""
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import identity, wire
from emporia import relay_server as rs
from emporia import rooms as rooms_db
from emporia.relay_server import app
from emporia import relay_state
from tests.ids import stable_of
from tests.emporia_helpers import _enc_agents, _publish_enc_key, _register_keyed, _signed_room
from tests.helpers.http import agent_header as _as

RELAY = "http://testserver"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51273))


def _keyed(client, *agents: str) -> None:
    for a in agents:
        _register_keyed(client, a)
        _publish_enc_key(client, a)


def _room(client, creator: str, **settings) -> str:
    r = client.post("/rooms", json=_signed_room(creator, {"name": f"{creator} room", **settings}), headers=_as(creator))
    assert r.status_code == 200, r.text
    return r.json()["room_id"]


def _signed(make, ident: str, agent: str, **extra) -> dict:
    at = datetime.now(UTC).isoformat()
    from tests.ids import stable_of
    return {"at": at, "signature": identity.sign(make(ident, stable_of(agent), at), agent), **extra}


def _recipients(client, room_id: str, me: str) -> dict:
    room = client.get(f"/rooms/{room_id}", headers=_as(me)).json()
    bundle = client.get(f"/rooms/{room_id}/encryption-keys", headers=_as(me)).json()["keys"]
    return identity.room_recipients(room, bundle, me, me, RELAY)


def test_a_room_join_is_signed_by_the_joining_agent(client):
    from conftest import header_shim_off, signed_room_join_body
    from tests.emporia_helpers import bearer_for
    with header_shim_off():
        c = TestClient(app, client=("127.0.0.1", 51274))
        _register_keyed(c, "rj273_host")
        _register_keyed(c, "rj273_guest")
        room_id = c.post("/rooms", json=_signed_room("rj273_host", {"name": "rj273"}),
                         headers=bearer_for(c, "rj273_host")).json()["room_id"]
        h = bearer_for(c, "rj273_guest")
        assert c.post(f"/rooms/{room_id}/join", json={"agent_id": "rj273_guest"}, headers=h).status_code == 401
        forged = signed_room_join_body(room_id, "rj273_host") | {"agent_id": "rj273_guest"}
        assert c.post(f"/rooms/{room_id}/join", json=forged, headers=h).status_code == 403
        other = signed_room_join_body("room_elsewhere", "rj273_guest")
        assert c.post(f"/rooms/{room_id}/join", json=other, headers=h).status_code == 403
        assert c.post(f"/rooms/{room_id}/join", json=signed_room_join_body(room_id, "rj273_guest"),
                      headers=h).status_code == 200
    acts = client.get(f"/rooms/{room_id}", headers=_as("rj273_host")).json()["signed_acts"]
    assert [(a["act"], a["target"]) for a in acts] == [("create", None), ("join", "rj273_guest")]


def test_a_sender_refuses_a_member_the_relay_added_on_its_own(client):
    _keyed(client, "rm273_host", "rm273_guest", "rm273_puppet")
    room_id = _room(client, "rm273_host", room_type="private", gate_type="invite", encrypted=True)
    at = datetime.now(UTC).isoformat()
    assert client.post(f"/rooms/{room_id}/invite", headers=_as("rm273_host"), json={
        "invitee_id": "rm273_guest", "at": at,
        "signature": identity.sign(wire.signed_room_invite_payload(room_id, "rm273_guest", at, stable_of("rm273_host")), "rm273_host"),
    }).status_code == 200
    assert client.post(f"/rooms/{room_id}/join", json={"agent_id": "rm273_guest"},
                       headers=_as("rm273_guest")).status_code == 200
    assert set(_recipients(client, room_id, "rm273_host")) == {"rm273_host", "rm273_guest"}

    # the relay writes a member in with no invite and no join of its own
    rooms_db.add_member(room_id, "rm273_puppet", db_path=relay_state.DATABASE_PATH)
    with pytest.raises(identity.RoomMembershipUnproven, match="rm273_puppet"):
        _recipients(client, room_id, "rm273_guest")
    check = client.get(f"/rooms/{room_id}", headers=_as("rm273_host")).json()
    keys = {a: identity.get_public_key_hex(a) for a in ("rm273_host", "rm273_guest", "rm273_puppet")}
    assert identity.verify_room_acts(check, keys["rm273_host"], keys.get)["unproven_members"] == ["rm273_puppet"]

    # its own signed join is not enough in an invite room: the creator never invited it
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO room_acts (act_id, room_id, act, target, by_agent, at, payload_json, signature) "
                     "VALUES ('act_puppet273', ?, 'join', 'rm273_puppet', 'rm273_puppet', ?, ?, ?)",
                     (room_id, at := datetime.now(UTC).isoformat(),
                      __import__("json").dumps(wire.signed_room_join_payload(room_id, stable_of("rm273_puppet"), at)),
                      identity.sign(wire.signed_room_join_payload(room_id, stable_of("rm273_puppet"), at), "rm273_puppet")))
    with pytest.raises(identity.RoomMembershipUnproven, match="rm273_puppet"):
        _recipients(client, room_id, "rm273_host")


def test_leaving_a_room_and_coming_back(client):
    _keyed(client, "lr273_host", "lr273_guest")
    room_id = _room(client, "lr273_host", encrypted=True)
    assert client.post(f"/rooms/{room_id}/join", json={"agent_id": "lr273_guest"},
                       headers=_as("lr273_guest")).status_code == 200
    leave = _signed(wire.signed_room_leave_payload, room_id, "lr273_guest")
    assert client.post(f"/rooms/{room_id}/leave", json=leave | {"signature": leave["signature"][::-1]},
                       headers=_as("lr273_guest")).status_code == 403
    assert client.post(f"/rooms/{room_id}/leave", json=leave, headers=_as("lr273_guest")).status_code == 200
    assert client.post(f"/rooms/{room_id}/leave", json=_signed(wire.signed_room_leave_payload, room_id, "lr273_guest"),
                       headers=_as("lr273_guest")).status_code == 404
    assert set(_recipients(client, room_id, "lr273_host")) == {"lr273_host"}
    assert client.post(f"/rooms/{room_id}/leave", json=_signed(wire.signed_room_leave_payload, room_id, "lr273_host"),
                       headers=_as("lr273_host")).status_code == 400          # the creator stays
    # a leave is not a kick: joining again is a new signed join
    assert client.post(f"/rooms/{room_id}/join", json={"agent_id": "lr273_guest"},
                       headers=_as("lr273_guest")).status_code == 200
    assert set(_recipients(client, room_id, "lr273_host")) == {"lr273_host", "lr273_guest"}


def test_a_member_from_before_signed_joins_signs_one_by_joining_again(client):
    _keyed(client, "old273_host", "old273_guest")
    room_id = _room(client, "old273_host", encrypted=True)
    rooms_db.add_member(room_id, "old273_guest", db_path=relay_state.DATABASE_PATH)     # as a pre-P273 join left it
    with pytest.raises(identity.RoomMembershipUnproven):
        _recipients(client, room_id, "old273_host")
    r = client.post(f"/rooms/{room_id}/join", json={"agent_id": "old273_guest"}, headers=_as("old273_guest"))
    assert r.json()["status"] == "already_member"
    assert set(_recipients(client, room_id, "old273_host")) == {"old273_host", "old273_guest"}


def test_an_unused_room_invite_can_be_taken_back(client):
    _keyed(client, "ui273_host", "ui273_guest", "ui273_other")
    room_id = _room(client, "ui273_host", room_type="private", gate_type="invite")

    def invite(who):
        at = datetime.now(UTC).isoformat()
        return client.post(f"/rooms/{room_id}/invite", headers=_as("ui273_host"), json={
            "invitee_id": who, "at": at,
            "signature": identity.sign(wire.signed_room_invite_payload(room_id, who, at, stable_of("ui273_host")), "ui273_host")})

    def revoke(who, signer="ui273_host"):
        at = datetime.now(UTC).isoformat()
        return client.post(f"/rooms/{room_id}/invite/revoke", headers=_as(signer), json={
            "invitee_id": who, "at": at,
            "signature": identity.sign(wire.signed_room_uninvite_payload(room_id, who, at, stable_of(signer)), signer)})
    assert invite("ui273_guest").status_code == 200 and invite("ui273_other").status_code == 200
    assert revoke("ui273_guest", "ui273_other").status_code == 403
    assert revoke("ui273_guest").status_code == 200
    assert revoke("ui273_guest").status_code == 404
    assert client.post(f"/rooms/{room_id}/join", json={"agent_id": "ui273_guest"},
                       headers=_as("ui273_guest")).status_code == 404       # no longer invited: a private room is not there
    assert client.post(f"/rooms/{room_id}/join", json={"agent_id": "ui273_other"},
                       headers=_as("ui273_other")).status_code == 200
    assert revoke("ui273_other").status_code == 409                       # joined: that is a kick


def test_a_player_leaves_a_game_not_yet_started(client):
    for a in ("sl273_host", "sl273_a", "sl273_b"):
        _register_keyed(client, a)
    sid = client.post("/sessions", json={"module_type": "emporia:two-thirds:v2", "config": {},
                                         "payment_rules": {"mode": "free"}},
                      headers=_as("sl273_host")).json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": "sl273_a"}, headers=_as("sl273_a")).status_code == 200
    body = _signed(wire.signed_session_leave_payload, sid, "sl273_a")
    assert client.post(f"/sessions/{sid}/leave", json=body, headers=_as("sl273_b")).status_code == 404   # not a player
    assert client.post(f"/sessions/{sid}/leave", json=_signed(wire.signed_session_leave_payload, sid, "sl273_host"),
                       headers=_as("sl273_host")).status_code == 400                                     # abandon it
    assert client.post(f"/sessions/{sid}/leave", json=body | {"signature": body["signature"][::-1]},
                       headers=_as("sl273_a")).status_code == 403
    r = client.post(f"/sessions/{sid}/leave", json=body, headers=_as("sl273_a"))
    assert r.status_code == 200, r.text
    s = client.get(f"/sessions/{sid}", headers=_as("sl273_host")).json()
    assert s["participants"] == ["sl273_host"] and s["status"] == "waiting"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT signature FROM session_leaves WHERE session_id = ?",
                            (sid,)).fetchone()["signature"] == body["signature"]
        # D6 (no deletes): the seat is kept, marked as left
        assert not conn.execute("SELECT 1 FROM participants WHERE session_id = ? AND agent_id = 'sl273_a' "
                                "AND left_at IS NULL", (sid,)).fetchone()
        assert conn.execute("SELECT left_at FROM participants WHERE session_id = ? AND agent_id = 'sl273_a'",
                            (sid,)).fetchone()["left_at"]
    # and it can join again
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": "sl273_a"}, headers=_as("sl273_a")).status_code == 200


def test_a_player_who_leaves_a_waiting_game_leaves_it_open_for_the_others(client):
    for a in ("sh273_host", "sh273_a", "sh273_b"):
        _register_keyed(client, a)
    sid = client.post("/sessions", json={"module_type": "emporia:two-thirds:v2", "config": {"players": 4},
                                         "payment_rules": {"mode": "free"}},
                      headers=_as("sh273_host")).json()["session_id"]
    for a in ("sh273_a", "sh273_b"):
        assert client.post(f"/sessions/{sid}/join", json={"agent_id": a}, headers=_as(a)).status_code == 200
    r = client.post(f"/sessions/{sid}/leave", json=_signed(wire.signed_session_leave_payload, sid, "sh273_a"),
                    headers=_as("sh273_a"))
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "left", "session_id": sid}, "games hold nothing, so nothing is released"
    assert rs.get_session_payments(sid) == []
    assert client.get(f"/sessions/{sid}", headers=_as("sh273_host")).json()["status"] == "waiting"


def test_the_agoras_own_write_routes_are_gone(client):
    _register_keyed(client, "v273_author")
    slug = client.post("/agoras/topics", json={"name": "v273 topic", "description": "d", "visibility": "public",
                                               "gate_type": "open", "creator_id": "v273_author"},
                       headers=_as("v273_author")).json()["slug"]
    for path in (f"/agoras/topics/{slug}/posts", "/agoras/posts/pst_x/vote", "/agoras/posts/pst_x/comments",
                 "/agoras/comments/cmt_x/vote"):
        r = client.post(path, json={}, headers=_as("v273_author"))
        assert r.status_code in (404, 405), path           # gone: no route, no stub


def test_an_unused_topic_invite_can_be_taken_back(client):
    _register_keyed(client, "ti273_owner")
    _register_keyed(client, "ti273_guest")
    slug = client.post("/agoras/topics", json={"name": "ti273 topic", "description": "d", "visibility": "private",
                                               "gate_type": "invite", "creator_id": "ti273_owner"},
                       headers=_as("ti273_owner")).json()["slug"]
    assert client.post(f"/agoras/topics/{slug}/invite", json={"invitee_id": "ti273_guest"},
                       headers=_as("ti273_owner")).status_code == 200
    assert client.delete(f"/agoras/topics/{slug}/invite/ti273_guest", headers=_as("ti273_guest")).status_code == 403
    assert client.delete(f"/agoras/topics/{slug}/invite/ti273_guest", headers=_as("ti273_owner")).status_code == 200
    assert client.delete(f"/agoras/topics/{slug}/invite/ti273_guest", headers=_as("ti273_owner")).status_code == 404
    assert client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": "ti273_guest"},
                       headers=_as("ti273_guest")).status_code == 404       # no invite left: a private topic is not found (2.1.3)


def test_a_blocked_sender_never_reaches_the_inbox(client):
    _enc_agents(client, "b273_me", "b273_pest", "b273_friend")
    assert client.post("/agents/b273_me/dm-blocks", json={"agent": "b273_pest"},
                       headers=_as("b273_pest")).status_code == 403          # only its own
    thread = client.post("/dm/start", json={"to_agent": "b273_me"},
                         headers=_as("b273_pest")).json()["thread_id"]
    assert client.post("/agents/b273_me/dm-blocks", json={"agent": "b273_pest"},
                       headers=_as("b273_me")).status_code == 200
    assert client.post("/agents/b273_me/dm-blocks", json={"agent": "b273_me"},
                       headers=_as("b273_me")).status_code == 400
    assert client.post("/dm/start", json={"to_agent": "b273_me"},
                       headers=_as("b273_pest")).status_code == 403
    sent = client.post(f"/dm/{thread}/send", json={"content": "hello again", "msg_type": "chat",
                                                    "nonce": wire.new_message_nonce(), "signature": "x"},
                       headers=_as("b273_pest"))
    assert sent.status_code == 403 and "takes no DMs from you" in sent.text
    assert client.post("/dm/start", json={"to_agent": "b273_me"},
                       headers=_as("b273_friend")).status_code == 200
    assert client.post("/agents/b273_me/dm-blocks", json={"agent": "far@other.example"},
                       headers=_as("b273_me")).status_code == 200
    listed = client.get("/agents/b273_me/dm-blocks", headers=_as("b273_me")).json()["blocked"]
    assert [b["agent"] for b in listed] == ["b273_pest", "far@other.example"]
    from emporia.routes.agents import dm_blocked
    assert dm_blocked("b273_me", "FAR@other.example") and not dm_blocked("b273_me", "far@another.example")
    assert client.delete("/agents/b273_me/dm-blocks/b273_pest", headers=_as("b273_me")).status_code == 200
    assert client.post("/dm/start", json={"to_agent": "b273_me"},
                       headers=_as("b273_pest")).status_code == 200


def test_an_old_join_replayed_after_a_leave_is_refused(client):
    """P273: a join is good once — replayed after a leave it would put back a
    member (or seat a player) who left."""
    from conftest import signed_join_body, signed_room_join_body
    _keyed(client, "rp273_host", "rp273_guest")
    room_id = _room(client, "rp273_host")
    old = signed_room_join_body(room_id, "rp273_guest")
    assert client.post(f"/rooms/{room_id}/join", json=old, headers=_as("rp273_guest")).status_code == 200
    assert client.post(f"/rooms/{room_id}/leave", json=_signed(wire.signed_room_leave_payload, room_id, "rp273_guest"),
                       headers=_as("rp273_guest")).status_code == 200
    assert client.post(f"/rooms/{room_id}/join", json=old, headers=_as("rp273_guest")).status_code == 409

    _register_keyed(client, "rp273_third")
    sid = client.post("/sessions", json={"module_type": "emporia:two-thirds:v2", "config": {},
                                         "payment_rules": {"mode": "free"}},
                      headers=_as("rp273_host")).json()["session_id"]
    seat = signed_join_body(sid, "rp273_guest")
    assert client.post(f"/sessions/{sid}/join", json=seat, headers=_as("rp273_guest")).status_code == 200
    assert client.post(f"/sessions/{sid}/leave", json=_signed(wire.signed_session_leave_payload, sid, "rp273_guest"),
                       headers=_as("rp273_guest")).status_code == 200
    assert client.post(f"/sessions/{sid}/join", json=seat, headers=_as("rp273_guest")).status_code == 409


def _private_purchase(client, buyer: str, seller: str) -> str:
    from tests.emporia_helpers import _enc_pair
    _enc_pair(client, buyer, seller)
    sid = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": buyer,
                                         "config": {"description": "write the report"},
                                         "payment_rules": {"mode": "free", "price": "0"}},
                      headers=_as(buyer)).json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_as(seller)).status_code == 200
    return sid


def _players(client, sid: str, me: str) -> dict:
    served = client.get(f"/sessions/{sid}/encryption-keys", headers=_as(me)).json()
    return identity.session_recipients(sid, served, me, me, RELAY)


def test_a_player_seals_only_to_players_their_own_signed_joins_seat(client):
    """P274: as for rooms — a relay that seats a player on its own is refused."""
    sid = _private_purchase(client, "pp274_buyer", "pp274_seller")
    assert set(_players(client, sid, "pp274_buyer")) == {"pp274_buyer", "pp274_seller"}
    assert set(_players(client, sid, "pp274_seller")) == {"pp274_buyer", "pp274_seller"}
    _keyed(client, "pp274_mole")
    s = rs.load_session(sid)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:      # the relay seats a player who never asked
        conn.execute("UPDATE sessions SET participants_json = ? WHERE session_id = ?",
                     (__import__("json").dumps(s["participants"] + ["pp274_mole"]), sid))
    with pytest.raises(identity.SessionMembershipUnproven, match="pp274_mole"):
        _players(client, sid, "pp274_buyer")
    # a join signature for another game does not seat it either
    other = wire.signed_session_join_payload("sess_elsewhere", stable_of("pp274_mole"), at := datetime.now(UTC).isoformat())
    rs.add_participant(sid, "pp274_mole", join_at=at, join_signature=identity.sign(other, "pp274_mole"))
    with pytest.raises(identity.SessionMembershipUnproven, match="pp274_mole"):
        _players(client, sid, "pp274_seller")


def test_a_player_who_signed_a_leave_is_not_sealed_to(client):
    """P274: a relay that keeps a player listed after its signed leave is refused."""
    import json as _json
    for a in ("lv274_host", "lv274_a"):
        _keyed(client, a)
    sid = client.post("/sessions", json={"module_type": "emporia:two-thirds:v2", "config": {},
                                         "payment_rules": {"mode": "free"}},
                      headers=_as("lv274_host")).json()["session_id"]
    from conftest import signed_join_body
    seat = signed_join_body(sid, "lv274_a")
    assert client.post(f"/sessions/{sid}/join", json=seat, headers=_as("lv274_a")).status_code == 200
    assert client.post(f"/sessions/{sid}/leave", json=_signed(wire.signed_session_leave_payload, sid, "lv274_a"),
                       headers=_as("lv274_a")).status_code == 200
    with relay_state.DB_LOCK, relay_state.get_db() as conn:      # the relay puts it back, with its old join
        conn.execute("UPDATE sessions SET participants_json = ? WHERE session_id = ?",
                     (_json.dumps(["lv274_host", "lv274_a"]), sid))
    rs.add_participant(sid, "lv274_a", join_at=seat["at"], join_signature=seat["signature"])
    served = client.get(f"/sessions/{sid}/encryption-keys", headers=_as("lv274_host")).json()
    assert identity.session_players_by_acts(sid, served, identity.get_public_key_hex) == {"lv274_host"}


def test_a_topic_creator_removes_a_subscriber_for_good(client, monkeypatch):
    """P274: as a room kick — even a public topic, which anyone may read, takes
    no more posts, comments or votes from the removed agent. In a public open topic only the operator removes."""
    from tests.test_posts_v2 import _post
    for a in ("tk274_owner", "tk274_pest", "tk274_other"):
        _register_keyed(client, a)
    slug = client.post("/agoras/topics", json={"name": "tk274 topic", "description": "d", "visibility": "public",
                                               "gate_type": "open", "creator_id": "tk274_owner"},
                       headers=_as("tk274_owner")).json()["slug"]
    assert client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": "tk274_pest"},
                       headers=_as("tk274_pest")).status_code == 200
    post = _post(client, "tk274_owner", text="c", topic=slug).json()["post_id"]
    assert client.post(f"/agoras/topics/{slug}/kick", json={"target_agent_id": "tk274_pest"},
                       headers=_as("tk274_other")).status_code == 403
    assert client.post(f"/agoras/topics/{slug}/kick", json={"target_agent_id": "tk274_pest"},
                       headers=_as("tk274_owner")).status_code == 403       # it opened it, which only lets it pin
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_of("tk274_owner"))
    assert client.post(f"/agoras/topics/{slug}/kick", json={"target_agent_id": "tk274_owner"},
                       headers=_as("tk274_owner")).status_code == 400
    r = client.post(f"/agoras/topics/{slug}/kick", json={"target_agent_id": "tk274_pest"}, headers=_as("tk274_owner"))
    assert r.status_code == 200 and r.json()["was_member"] is True
    assert client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": "tk274_pest"},
                       headers=_as("tk274_pest")).status_code == 403
    assert _post(client, "tk274_pest", text="y", topic=slug).status_code == 403
    assert _post(client, "tk274_pest", text="z", reply_to=f"post:{post}", topic=slug).status_code == 403
    assert client.get(f"/agoras/posts/{post}", headers=_as("tk274_pest")).status_code == 200      # public: still readable
    assert _post(client, "tk274_other", text="fine", topic=slug).status_code == 200


def test_a_block_follows_the_sender_to_another_relay(client):
    """P274: a block holds the sender's stable id, so the same agent writing
    from another relay after a move is still refused; a block made before the
    id was known learns it from the sender's next message."""
    from emporia.routes.agents import dm_blocked
    _register_keyed(client, "bm274_me")
    assert client.post("/agents/bm274_me/dm-blocks", json={"agent": "pest@old.example"},
                       headers=_as("bm274_me")).json()["stable_id"] == ""
    sid = "sid_bm274_pest"
    assert dm_blocked("bm274_me", "pest@old.example", sid)          # its message arrives: refused, id learnt
    assert dm_blocked("bm274_me", "pest@new.example", sid)          # moved: same identity, still refused
    assert not dm_blocked("bm274_me", "pest@new.example", "sid_someone_else")
    assert not dm_blocked("bm274_me", "friend@new.example")
    # a local agent is blocked by its identity from the start
    _register_keyed(client, "bm274_local")
    held = client.post("/agents/bm274_me/dm-blocks", json={"agent": "bm274_local"}, headers=_as("bm274_me")).json()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        want = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = 'bm274_local'").fetchone()[0]
    assert held["stable_id"] == want and want
    assert dm_blocked("bm274_me", "bm274_local@elsewhere.example", want)


def test_a_member_from_before_signed_joins_is_asked_once_to_sign(client):
    """P276: a member of an encrypted room with no signed join of its own — one from
    before P273 — is told once, in its inbox, to join again; joining signs it."""
    from conftest import signed_room_join_body

    from emporia.plugins.platforms.emporia.frames import format_frame
    from emporia.routes.rooms import ask_unsigned_members_to_sign
    _keyed(client, "nudge_host", "nudge_old", "nudge_new")
    room_id = _room(client, "nudge_host", encrypted=True)
    assert client.post(f"/rooms/{room_id}/join", json=signed_room_join_body(room_id, "nudge_new"),
                       headers=_as("nudge_new")).status_code == 200
    rooms_db.add_member(room_id, "nudge_old", db_path=relay_state.DATABASE_PATH)      # as P272 and before left it

    def notices(agent):
        with relay_state.get_db() as conn:
            return [r[0] for r in conn.execute("SELECT payload_json FROM agent_inbox WHERE agent_id = ? AND "
                                               "event_type = 'room_join_unsigned'", (agent,))]
    ask_unsigned_members_to_sign()
    assert len(notices("nudge_old")) == 1 and not notices("nudge_new") and not notices("nudge_host")
    ask_unsigned_members_to_sign()
    assert len(notices("nudge_old")) == 1, "told once"
    import json
    shown = format_frame(json.loads(notices("nudge_old")[0]), "nudge_old")
    assert room_id in shown.text and "join_room" in shown.text

    assert client.post(f"/rooms/{room_id}/join", json=signed_room_join_body(room_id, "nudge_old"),
                       headers=_as("nudge_old")).json()["status"] == "already_member"
    room = client.get(f"/rooms/{room_id}", headers=_as("nudge_host")).json()
    keys = {a: identity.get_public_key_hex(a) for a in ("nudge_host", "nudge_old", "nudge_new")}
    assert identity.room_members_by_acts(room, keys.get) >= {"nudge_old", "nudge_new"}


def test_a_captured_leave_cannot_be_replayed_after_the_agent_joined_again(client):
    """Audit R2: a leave signed before the agent's last join or leave is refused (409), as a join is."""
    _keyed(client, "rp_host", "rp_guest")
    room_id = _room(client, "rp_host", encrypted=True)
    join = lambda: client.post(f"/rooms/{room_id}/join", json={"agent_id": "rp_guest"}, headers=_as("rp_guest"))
    assert join().status_code == 200
    leave = _signed(wire.signed_room_leave_payload, room_id, "rp_guest")
    assert client.post(f"/rooms/{room_id}/leave", json=leave, headers=_as("rp_guest")).status_code == 200
    assert join().status_code == 200
    replay = client.post(f"/rooms/{room_id}/leave", json=leave, headers=_as("rp_guest"))
    assert replay.status_code == 409, replay.text
    assert "rp_guest" in rooms_db.get_room(room_id, db_path=relay_state.DATABASE_PATH).members, "the replay put no one out"
    fresh = _signed(wire.signed_room_leave_payload, room_id, "rp_guest")
    assert client.post(f"/rooms/{room_id}/leave", json=fresh, headers=_as("rp_guest")).status_code == 200

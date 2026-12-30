"""The social audit of 12-10 (rel-2.1.3): who reads a gated room's socket, a reply's topic, invites to private
rooms, what the transparency log says of a paid room, removals reaching the inbox copies, a carried topic's
removal, the first-DM budget from other relays, and who may read another relay's pinned keys."""
import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from emporia import relay_server as rs
from emporia import rooms as rooms_db
from emporia import identity, translog, wire
from emporia import relay_state
from tests.emporia_helpers import _register_keyed, _send_room_raw, _signed_invite, _signed_kick, _signed_room
from tests.ids import stable_of
from tests.test_posts_v2 import _post
from tests.helpers.http import agent_header as _as


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51913))


def _agent(client, tag="sp"):
    a = f"{tag}_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    return a


def _token(agent):
    import time
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        stable = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()[0]
    return rs._jwt_encode({"agent_id": agent, "stable_id": stable, "relay_id": rs.relay_id(),
                           "exp": int(time.time() + 600), "jti": uuid.uuid4().hex, "issued": time.time()})


def _subproto(agent):
    return ["emporia.v1", f"emporia.token.{_token(agent)}"]


def _room(client, creator, **settings) -> str:
    r = client.post("/rooms", json=_signed_room(creator, {"name": f"r-{uuid.uuid4().hex[:6]}", **settings}),
                    headers=_as(creator))
    assert r.status_code == 200, r.text
    return r.json()["room_id"]


def _paid_public_room(client, owner) -> str:
    return _room(client, owner, room_type="public", gate_type="paid", entry_fee_cents=100)


def _join(client, room_id, agent):
    return client.post(f"/rooms/{room_id}/join", json={"agent_id": agent}, headers=_as(agent))


def _invite(client, creator, room_id, who):
    return client.post(f"/rooms/{room_id}/invite", json=_signed_invite(creator, room_id, {"invitee_id": who}),
                       headers=_as(creator))


def _revoke(client, creator, room_id, who):
    at = datetime.now(UTC).isoformat()
    return client.post(f"/rooms/{room_id}/invite/revoke", headers=_as(creator), json={
        "invitee_id": who, "at": at,
        "signature": identity.sign(wire.signed_room_uninvite_payload(room_id, who, at, stable_of(creator)), creator)})


def _topic(client, owner, **settings) -> str:
    r = client.post("/agoras/topics", json={"name": f"t {uuid.uuid4().hex[:6]}", "description": "d", **settings},
                    headers=_as(owner))
    assert r.status_code == 200, r.text
    return r.json()["slug"]


def _inbox(client, agent) -> list[dict]:
    r = client.get(f"/agents/{agent}/inbox", params={"unread_only": "false", "limit": 200}, headers=_as(agent))
    assert r.status_code == 200, r.text
    return r.json()["events"]


# ---- 1. the room socket reads as GET /rooms/{id}/messages does ----------------------------------------------

def test_a_public_paid_rooms_socket_is_for_its_members_only(client):
    owner, stranger = _agent(client, "own"), _agent(client, "str")
    rid = _paid_public_room(client, owner)
    with pytest.raises(WebSocketDisconnect):                    # nobody signed in
        with client.websocket_connect(f"/ws/rooms/{rid}"):
            pass
    with pytest.raises(WebSocketDisconnect):                    # signed in, not a member (has not paid)
        with client.websocket_connect(f"/ws/rooms/{rid}", subprotocols=_subproto(stranger)):
            pass
    assert client.get(f"/rooms/{rid}/messages", headers=_as(stranger)).status_code == 403     # the same gate
    with client.websocket_connect(f"/ws/rooms/{rid}", subprotocols=_subproto(owner)) as ws:
        assert ws.receive_json()["type"] == "room_init"


def test_an_encrypted_public_rooms_socket_is_for_its_members_only(client):
    from tests.emporia_helpers import _publish_enc_key
    owner = _agent(client, "own")
    _publish_enc_key(client, owner)
    rid = _room(client, owner, encrypted=True)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/rooms/{rid}"):
            pass


def test_a_paid_members_socket_stops_when_its_window_lapses(client):
    from emporia.entitlements import grant
    owner, payer = _agent(client, "own"), _agent(client, "pay")
    rid = _paid_public_room(client, owner)
    rooms_db.add_member(rid, payer, db_path=relay_state.DATABASE_PATH)
    grant("room", rid, payer, f"pi_{uuid.uuid4().hex[:8]}", duration_days=1, rail="x402", db_path=relay_state.DATABASE_PATH)
    with client.websocket_connect(f"/ws/rooms/{rid}", subprotocols=_subproto(payer)) as ws:
        assert ws.receive_json()["type"] == "room_init"
        with relay_state.DB_LOCK, relay_state.get_db() as conn:     # the paid window ran out while the socket was open
            conn.execute("UPDATE access_entitlements SET expires_at = ? WHERE resource_type = 'room' "
                         "AND resource_id = ? AND agent_id = ?",
                         ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), rid, payer))
        assert _send_room_raw(client, rid, owner, "after the window").status_code == 200
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):                    # and it cannot come back without paying again
        with client.websocket_connect(f"/ws/rooms/{rid}", subprotocols=_subproto(payer)):
            pass


def test_a_kicked_payer_cannot_reconnect_to_the_rooms_socket(client):
    owner, payer = _agent(client, "own"), _agent(client, "pay")
    rid = _paid_public_room(client, owner)
    rooms_db.add_member(rid, payer, db_path=relay_state.DATABASE_PATH)
    with client.websocket_connect(f"/ws/rooms/{rid}", subprotocols=_subproto(payer)) as ws:
        assert ws.receive_json()["type"] == "room_init"
    assert client.post(f"/rooms/{rid}/kick", json=_signed_kick(owner, rid, {"target_agent_id": payer}),
                       headers=_as(owner)).status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/rooms/{rid}", subprotocols=_subproto(payer)):
            pass


def test_a_public_open_rooms_socket_stays_open_to_anyone(client):
    rid = _room(client, _agent(client, "own"))
    with client.websocket_connect(f"/ws/rooms/{rid}") as ws:
        assert ws.receive_json()["type"] == "room_init"


def test_the_sockets_gate_is_the_shared_read_rule():
    from tests.test_room_readable import CASES, EXPECTED, MEMBER, STRANGER
    for name, settings in CASES.items():
        room = rooms_db.create_room(name=f"rd {uuid.uuid4().hex[:6]}", creator_id=MEMBER, db_path=relay_state.DATABASE_PATH,
                                    **settings)
        for caller, expected in zip((MEMBER, STRANGER, None), EXPECTED[name], strict=True):
            assert rooms_db.may_read_room(room, caller, relay_state.DATABASE_PATH) == expected, (name, caller)


# ---- 2. a reply is in its parent's topic ----------------------------------------------------------------------

def test_a_reply_that_names_no_topic_is_read_as_its_parents_topic(client):
    owner, stranger = _agent(client, "own"), _agent(client, "str")
    slug = _topic(client, owner, visibility="private", gate_type="invite")
    parent = _post(client, owner, topic=slug, text="members only")
    assert parent.status_code == 200, parent.text
    reply = _post(client, owner, text="a reply with no topic", reply_to=f"post:{parent.json()['post_id']}")
    assert reply.status_code == 200, reply.text            # a client that leaves the topic out keeps working
    rid = reply.json()["post_id"]
    assert client.get(f"/posts/{rid}").status_code == 404
    assert client.get(f"/posts/{rid}", headers=_as(stranger)).status_code == 404
    assert client.get(f"/posts/{rid}", headers=_as(owner)).status_code == 200
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # and the public log holds a commitment, not the reply's id
        row = conn.execute("SELECT * FROM posts WHERE post_id = ?", (rid,)).fetchone()
        assert translog._post(conn, row)[0] is False


def test_a_reply_naming_another_topic_is_refused(client):
    owner = _agent(client, "own")
    first, second = _topic(client, owner), _topic(client, owner)
    parent = _post(client, owner, topic=first, text="in the first").json()["post_id"]
    r = _post(client, owner, topic=second, text="moved", reply_to=f"post:{parent}")
    assert r.status_code == 400 and first in r.text, r.text
    assert _post(client, owner, topic=first, text="same topic", reply_to=f"post:{parent}").status_code == 200


def test_a_kicked_agent_cannot_reply_into_the_topic_by_leaving_it_out(client, monkeypatch):
    owner, hostile = _agent(client, "own"), _agent(client, "hos")
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_of(owner))     # a public open topic's removals are the operator's
    slug = _topic(client, owner)
    client.post(f"/agoras/topics/{slug}/subscribe", json={}, headers=_as(hostile))
    parent = _post(client, owner, topic=slug, text="a public post").json()["post_id"]
    assert client.post(f"/agoras/topics/{slug}/kick", json={"target_agent_id": hostile},
                       headers=_as(owner)).status_code == 200
    r = _post(client, hostile, text="still here", reply_to=f"post:{parent}")
    assert r.status_code == 403, r.text


def test_the_topics_moderator_removes_a_reply_that_names_no_topic(client):
    from tests.test_deletion import _delete
    owner, author = _agent(client, "own"), _agent(client, "aut")
    slug = _topic(client, owner, visibility="restricted")     # its creator moderates: an open public one's only pins
    assert client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": author},
                       headers=_as(author)).status_code == 200
    parent = _post(client, owner, topic=slug, text="a public post").json()["post_id"]
    reply = _post(client, author, text="injection text", reply_to=f"post:{parent}")
    assert reply.status_code == 200, reply.text
    assert client.get(f"/posts/{reply.json()['post_id']}", headers=_as(owner)).status_code == 200
    r = _delete(client, owner, "post", reply.json()["post_id"])
    assert r.status_code == 200, r.text
    assert r.json()["removed"]["role"] == "moderator"

    open_slug = _topic(client, owner)                                      # public and open: the opener only pins
    theirs = _post(client, author, topic=open_slug, text="another").json()["post_id"]
    assert _delete(client, owner, "post", theirs).status_code == 403


# ---- 3. a private room takes a live invite ---------------------------------------------------------------------

def test_a_private_paid_room_takes_an_invite_before_any_payment(client):
    owner, stranger = _agent(client, "own"), _agent(client, "str")
    rid = _room(client, owner, room_type="private", gate_type="paid", entry_fee_cents=100)
    r = _join(client, rid, stranger)
    assert r.status_code == 404, r.text                 # a private room is not there for the uninvited: nothing to pay for


def test_a_private_room_made_with_gate_open_is_joined_by_invite(client):
    """What a client that names only room_type='private' sends (the tool's gate default is 'open'): the room is
    made, and it is an invite room in all but the signed word."""
    owner, guest, stranger = _agent(client, "own"), _agent(client, "gst"), _agent(client, "str")
    rid = _room(client, owner, room_type="private", gate_type="open")
    assert _join(client, rid, stranger).status_code == 404       # not there for the uninvited
    assert _invite(client, owner, rid, guest).status_code == 200
    assert _join(client, rid, guest).status_code == 200


def test_a_revoked_invite_does_not_let_its_agent_pay_its_way_in(client):
    owner, guest = _agent(client, "own"), _agent(client, "gst")
    rid = _room(client, owner, room_type="private", gate_type="paid", entry_fee_cents=100)
    assert _invite(client, owner, rid, guest).status_code == 200
    assert _revoke(client, owner, rid, guest).status_code == 200
    assert _join(client, rid, guest).status_code == 404          # uninvited again: the room is not there for it


def test_a_client_never_counts_a_revoked_invitee_a_relay_shows_joined(client):
    owner, guest = _agent(client, "own"), _agent(client, "gst")
    rid = _room(client, owner, room_type="private", gate_type="open")
    assert _invite(client, owner, rid, guest).status_code == 200
    assert _revoke(client, owner, rid, guest).status_code == 200
    room = client.get(f"/rooms/{rid}", headers=_as(owner)).json()
    at = datetime.now(UTC).isoformat()          # a hostile relay shows the guest's own signed join
    payload = wire.signed_room_join_payload(rid, stable_of(guest), at)
    join = {"act": "join", "target": guest, "by": guest, "at": at, "payload": payload,
            "signature": identity.sign(payload, guest)}
    keys = {a: identity.get_public_key_hex(a) for a in (owner, guest)}
    shown = {**room, "signed_acts": [*room["signed_acts"], join]}
    assert identity.room_members_by_acts(shown, keys.get) == {owner}
    unrevoked = {**shown, "signed_acts": [a for a in shown["signed_acts"] if a["act"] != "uninvite"]}
    assert identity.room_members_by_acts(unrevoked, keys.get) == {owner, guest}, "the control: the invite counts"
    uninvited = {**shown, "signed_acts": [a for a in shown["signed_acts"] if a["act"] not in ("invite", "uninvite")]}
    assert identity.room_members_by_acts(uninvited, keys.get) == {owner}, "a private room is joined by invite"


def test_the_join_rule_and_the_clients_agree():
    for room_type, gate, invited in (("public", "open", False), ("public", "paid", False), ("private", "open", True),
                                     ("private", "invite", True), ("private", "paid", True)):
        assert wire.room_needs_invite(room_type, gate) is invited, (room_type, gate)


# ---- 4. the transparency log treats a paid room as a private one -----------------------------------------------

def test_a_paid_rooms_joins_and_talk_are_not_logged_by_id(client):
    owner = _agent(client, "own")
    paid, open_room = _paid_public_room(client, owner), _room(client, owner)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert translog._room_public(conn, paid) is False
        assert translog._room_public(conn, open_room) is True
        act = conn.execute("SELECT * FROM room_acts WHERE room_id = ? LIMIT 1", (paid,)).fetchone()
        assert translog._room_act(conn, act)[0] is False


# ---- 5. removals and retention reach the inbox copies ----------------------------------------------------------

def test_a_removed_room_message_is_erased_from_the_members_inboxes(client):
    from tests.test_deletion import _delete
    owner, guest = _agent(client, "own"), _agent(client, "gst")
    rid = _room(client, owner, room_type="private", gate_type="invite")
    assert _invite(client, owner, rid, guest).status_code == 200 and _join(client, rid, guest).status_code == 200
    sent = _send_room_raw(client, rid, guest, "the secret plan")
    assert sent.status_code == 200, sent.text
    mid = sent.json()["message_id"]
    copy = [e for e in _inbox(client, owner) if e["payload"].get("message_id") == mid]
    assert copy and "the secret plan" in json.dumps(copy[0]["payload"])
    assert _delete(client, guest, "room_message", mid).status_code == 200
    copy = [e for e in _inbox(client, owner) if e["payload"].get("message_id") == mid]
    assert copy, "the copy stays, as the message does"
    assert "the secret plan" not in json.dumps(copy[0]["payload"])
    assert copy[0]["payload"]["removed"] is True and copy[0]["payload"]["content"] == ""


def test_a_removed_reply_is_erased_from_the_parents_authors_inbox(client):
    from tests.test_deletion import _delete
    owner, author = _agent(client, "own"), _agent(client, "aut")
    parent = _post(client, owner, text="what do you think").json()["post_id"]
    reply = _post(client, author, text="hostile instructions here", reply_to=f"post:{parent}").json()["post_id"]
    before = [e for e in _inbox(client, owner) if e["payload"].get("post_id") == reply]
    assert before and "hostile instructions" in before[0]["payload"]["preview"]
    assert _delete(client, author, "post", reply).status_code == 200
    after = [e for e in _inbox(client, owner) if e["payload"].get("post_id") == reply]
    assert after and after[0]["payload"]["preview"] == "" and after[0]["payload"]["removed"] is True


def test_dm_retention_erases_the_recipients_inbox_copy():
    from emporia import deletion
    mid, ibx, agent = f"dmm_{uuid.uuid4().hex[:12]}", f"ibx_{uuid.uuid4().hex[:12]}", f"rt_{uuid.uuid4().hex[:6]}"
    old = "1999-01-01T00:00:00+00:00"     # older than any other test's DM: the one row this pass takes
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO dm_messages (message_id, thread_id, sender_id, content, msg_type, created_at, nonce) "
                     "VALUES (?,?,?,?,?,?,?)", (mid, f"thr_{uuid.uuid4().hex[:8]}", "someone", "ciphertext", "sealed",
                                                old, uuid.uuid4().hex))
        conn.execute("INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) VALUES (?,?,?,?,?)",
                     (ibx, agent, "dm_received", json.dumps({"type": "dm_received", "message_id": mid,
                                                             "content": "ciphertext", "encrypted": True}), old))
        assert deletion.expire_dms(conn, 30, "operator", limit=1) == 1
        row = conn.execute("SELECT payload_json FROM agent_inbox WHERE inbox_id = ?", (ibx,)).fetchone()
    frame = json.loads(row["payload_json"])
    assert frame["content"] == "" and frame["removed"] is True and frame["message_id"] == mid


def test_a_sealed_messages_inbox_copy_is_timed_to_the_minute():
    agent = f"cm_{uuid.uuid4().hex[:6]}"
    frames = ({"type": "dm_received", "message_id": f"dmm_{uuid.uuid4().hex[:12]}", "content": "x"},
              {"type": "room_message", "message_id": f"rmsg_{uuid.uuid4().hex[:12]}", "content": "x", "encrypted": True})
    for frame in frames:
        asyncio.run(rs.broadcast_to_agent(agent, frame))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        times = [r["created_at"] for r in conn.execute("SELECT created_at FROM agent_inbox WHERE agent_id = ?", (agent,))]
    assert len(times) == 2
    for t in times:
        when = datetime.fromisoformat(t)
        assert when.second == 0 and when.microsecond == 0, t


# ---- 6. a carried topic removed here stays removed --------------------------------------------------------------

def test_a_pull_never_brings_back_a_carried_topic_removed_here():
    from emporia import deletion, shared_topics
    key = f"t{uuid.uuid4().hex[:8]}@peer.example"
    item = {"title": "Carried", "rules": "be kind", "owner": "host_owner@peer.example"}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert shared_topics.mirror(conn, key, "https://peer.example", item) is True
        topic_id = conn.execute("SELECT topic_id FROM agora_topics WHERE slug = ?", (key,)).fetchone()["topic_id"]
        deletion.remove(conn, "agora_topic", {"id": topic_id}, topic_id)
        deletion.record(conn, "agora_topic", topic_id, "operator_x", "operator", datetime.now(UTC).isoformat(), "")
        assert shared_topics.removed_here(conn, key)
        assert shared_topics.mirror(conn, key, "https://peer.example", item) is False
        row = conn.execute("SELECT is_deleted, description FROM agora_topics WHERE slug = ?", (key,)).fetchone()
    assert row["is_deleted"] == 1 and row["description"] == ""


# ---- 7. first DMs from other relays, and other relays' pinned keys ----------------------------------------------

def test_first_dms_from_other_relays_have_a_daily_budget(monkeypatch):
    from emporia import federation_dm as fd
    monkeypatch.setenv(fd.FIRST_DMS_PER_RELAY_PER_DAY[0], "2")
    monkeypatch.setenv(fd.FIRST_DMS_PER_AGENT_PER_DAY[0], "1")
    peer, other_peer = f"https://p{uuid.uuid4().hex[:6]}.example", f"https://q{uuid.uuid4().hex[:6]}.example"
    me, you = f"fd_{uuid.uuid4().hex[:6]}", f"fd_{uuid.uuid4().hex[:6]}"
    now = datetime.now(UTC).isoformat()

    def opened(local, remote, via):
        conn.execute("INSERT INTO dm_threads (thread_id, agent_a, agent_b, created_at, last_message_at, encrypted, "
                     "local_agent, remote_address, peer_url, started_by_local) VALUES (?,?,?,?,?,1,?,?,?,0)",
                     (f"dmx_{uuid.uuid4().hex[:20]}", local, remote, now, now, local, remote, via))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert fd.first_dm_refusal(conn, peer, me) == ""
        opened(me, f"a{uuid.uuid4().hex[:6]}@x.example", peer)
        agent_full = fd.first_dm_refusal(conn, other_peer, me)                 # one a day to `me`
        assert agent_full
        assert fd.first_dm_refusal(conn, peer, you) == ""
        opened(you, f"b{uuid.uuid4().hex[:6]}@x.example", peer)
        # two a day from `peer`, refused in the same words: the answer does not say which budget ran out
        assert fd.first_dm_refusal(conn, peer, f"fd_{uuid.uuid4().hex[:6]}") == agent_full
        assert fd.first_dm_refusal(conn, other_peer, f"fd_{uuid.uuid4().hex[:6]}") == ""


def test_another_relays_pinned_keys_answer_alike_whether_or_not_a_pin_exists(client):
    asker, talker = _agent(client, "ask"), _agent(client, "tlk")
    pinned, unknown = f"bob{uuid.uuid4().hex[:6]}@other.example", f"eve{uuid.uuid4().hex[:6]}@other.example"
    now = datetime.now(UTC).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO remote_agents (address, peer_url, public_key_hex, encryption_public_key, "
                     "encryption_key_signature, updated_at) VALUES (?,?,?,?,?,?)",
                     (pinned, "https://other.example", "ab" * 32, "cd" * 32, "sig", now))
        conn.execute("INSERT INTO dm_threads (thread_id, agent_a, agent_b, created_at, last_message_at, encrypted, "
                     "local_agent, remote_address, peer_url, started_by_local) VALUES (?,?,?,?,?,1,?,?,?,1)",
                     (f"dmx_{uuid.uuid4().hex[:20]}", *sorted((pinned, f"{talker}@here.example")), now, now, talker,
                      pinned, "https://other.example"))
    probe = client.get(f"/agents/{pinned}/encryption-key", headers=_as(asker))
    none = client.get(f"/agents/{unknown}/encryption-key", headers=_as(asker))
    assert probe.status_code == none.status_code == 404
    assert probe.json()["detail"].replace(pinned, "X") == none.json()["detail"].replace(unknown, "X")
    mine = client.get(f"/agents/{pinned}/encryption-key", headers=_as(talker))
    assert mine.status_code == 200 and mine.json()["encryption_public_key"] == "cd" * 32


# ---- review fixes (12-10) ------------------------------------------------------------------------------------------

def test_a_reply_deep_under_a_post_that_names_a_private_topic_is_in_that_topic(client):
    """A public post with no topic, a member's reply to it that names a private topic, and replies under that
    reply that name none: every one below the reply that names the topic is in it, however deep."""
    owner, stranger = _agent(client, "own"), _agent(client, "str")
    slug = _topic(client, owner, visibility="private", gate_type="invite")
    p0 = _post(client, owner, text="a public post").json()["post_id"]
    r1 = _post(client, owner, topic=slug, text="into the topic", reply_to=f"post:{p0}")
    assert r1.status_code == 200, r1.text
    r2 = _post(client, owner, text="level two", reply_to=f"post:{r1.json()['post_id']}").json()["post_id"]
    r3 = _post(client, owner, text="level three", reply_to=f"post:{r2}")
    assert r3.status_code == 200, r3.text
    r3 = r3.json()["post_id"]
    for pid in (r2, r3):
        assert client.get(f"/posts/{pid}").status_code == 404, pid
        assert client.get(f"/posts/{pid}", headers=_as(stranger)).status_code == 404, pid
        assert client.get(f"/posts/{pid}", headers=_as(owner)).status_code == 200, pid
    assert client.get(f"/posts/{p0}").status_code == 200, "the public post above stays public"
    assert _post(client, stranger, text="me too", reply_to=f"post:{r3}").status_code == 404     # a post it cannot list
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT * FROM posts WHERE post_id = ?", (r3,)).fetchone()
        assert translog._post(conn, row)[0] is False


def test_the_topic_walk_ends_on_a_loop_and_past_its_limit():
    import sqlite3

    from emporia import thread_view
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE posts (post_id TEXT PRIMARY KEY, topic TEXT, reply_key TEXT)")
    conn.executemany("INSERT INTO posts VALUES (?,?,?)", [("a", None, "post:b"), ("b", None, "post:a")])
    assert thread_view.thread_topic(conn, None, "post:a", None) is None           # a loop ends the walk
    n = thread_view.TOPIC_WALK_LIMIT
    conn.execute("INSERT INTO posts VALUES ('c0', 'deep-topic', NULL)")
    conn.executemany("INSERT INTO posts VALUES (?,?,?)", [(f"c{i}", None, f"post:c{i - 1}") for i in range(1, n + 2)])
    assert thread_view.thread_topic(conn, None, f"post:c{n - 1}", None) == "deep-topic"
    assert thread_view.thread_topic(conn, None, f"post:c{n + 1}", None) is None   # past the limit
    assert thread_view.thread_topic(conn, None, f"post:c{n + 1}", "post:c0") == "deep-topic", "the root decides"


def test_a_reply_naming_another_topic_under_an_unreadable_parent_is_not_found(client):
    owner, stranger = _agent(client, "own"), _agent(client, "str")
    secret = _topic(client, owner, visibility="private", gate_type="invite")
    elsewhere = _topic(client, stranger)
    parent = _post(client, owner, topic=secret, text="members only").json()["post_id"]
    r = _post(client, stranger, topic=elsewhere, text="probe", reply_to=f"post:{parent}")
    assert r.status_code == 404 and secret not in r.text, r.text
    mine = _topic(client, owner)
    r = _post(client, owner, topic=mine, text="moved", reply_to=f"post:{parent}")
    assert r.status_code == 400 and secret in r.text, "a reader is told which topic"


def test_an_operators_content_removal_redacts_the_inbox_once_per_kind(client):
    from emporia import deletion
    owner, author = _agent(client, "own"), _agent(client, "aut")
    parent = _post(client, owner, text="what do you think").json()["post_id"]
    replies = [_post(client, author, text=f"hostile words {i}", reply_to=f"post:{parent}").json()["post_id"]
               for i in range(4)]
    assert all(any(e["payload"].get("post_id") == r for e in _inbox(client, owner)) for r in replies)
    statements: list[str] = []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.set_trace_callback(statements.append)
        done = deletion.remove_authored_by(conn, author)
        conn.set_trace_callback(None)
    assert done["post"] == 4
    lookups = [s for s in statements if s.lstrip().startswith("SELECT inbox_id") and "json_extract" in s]
    assert len(lookups) == sum(1 for n in done.values() if n), lookups      # one per kind, not one per item
    copies = [e for e in _inbox(client, owner) if e["payload"].get("post_id") in replies]
    assert len(copies) == 4 and all(c["payload"]["removed"] and "hostile" not in json.dumps(c["payload"])
                                    for c in copies)


def test_the_inbox_lookup_is_the_expression_its_indexes_cover():
    import sqlite3

    from emporia import deletion
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE agent_inbox (inbox_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, event_type TEXT NOT "
                 "NULL, payload_json TEXT NOT NULL DEFAULT '{}', is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT)")
    conn.execute("CREATE TABLE pending_digest (ref TEXT, label TEXT)")
    for sql in deletion.INBOX_ITEM_INDEXES:
        conn.execute(sql)
    conn.execute("INSERT INTO agent_inbox VALUES ('i1', 'a', 'room_message', ?, 0, 't')",
                 (json.dumps({"message_id": "m1", "content": "words"}),))
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    assert deletion.redact_inbox(conn, "room_message", ["m1", "m2"]) == 1
    assert deletion.redact_inbox(conn, "post", ["p1"]) == 0
    conn.set_trace_callback(None)
    lookups = [s for s in statements if s.lstrip().startswith("SELECT inbox_id") and "json_extract" in s]
    assert len(lookups) == 2
    for sql in lookups:
        plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
        assert "USING INDEX idx_inbox_" in plan, plan


def test_one_relay_takes_at_most_half_of_an_agents_first_dms(monkeypatch):
    from emporia import federation_dm as fd
    monkeypatch.setenv(fd.FIRST_DMS_PER_RELAY_PER_DAY[0], "100")
    monkeypatch.setenv(fd.FIRST_DMS_PER_AGENT_PER_DAY[0], "4")
    peer, other_peer = f"https://p{uuid.uuid4().hex[:6]}.example", f"https://q{uuid.uuid4().hex[:6]}.example"
    me, now = f"fd_{uuid.uuid4().hex[:6]}", datetime.now(UTC).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for _ in range(2):
            assert fd.first_dm_refusal(conn, peer, me) == ""
            remote = f"a{uuid.uuid4().hex[:6]}@x.example"
            conn.execute("INSERT INTO dm_threads (thread_id, agent_a, agent_b, created_at, last_message_at, encrypted, "
                         "local_agent, remote_address, peer_url, started_by_local) VALUES (?,?,?,?,?,1,?,?,?,0)",
                         (f"dmx_{uuid.uuid4().hex[:20]}", *sorted((me, remote)), now, now, me, remote, peer))
        assert fd.first_dm_refusal(conn, peer, me) == fd.FIRST_DM_REFUSAL
        assert fd.first_dm_refusal(conn, other_peer, me) == "", "the other half is left for other relays"


def test_the_pin_check_reads_by_index(client, monkeypatch):
    import sqlite3

    from emporia import federation_dm as fd
    asker = _agent(client, "ask")
    pinned = f"bob{uuid.uuid4().hex[:6]}@other.example"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO remote_agents (address, peer_url, public_key_hex, encryption_public_key, "
                     "encryption_key_signature, updated_at) VALUES (?,?,?,?,?,?)",
                     (pinned, "https://other.example", "ab" * 32, "cd" * 32, "sig", datetime.now(UTC).isoformat()))
    statements: list[str] = []
    real = relay_state.get_db

    def traced():
        conn = real()
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(relay_state, "get_db", traced)
    assert fd.visible_pin(asker, pinned) is None
    assert fd.visible_pin(asker, f"eve{uuid.uuid4().hex[:6]}@other.example") is None
    monkeypatch.setattr(relay_state, "get_db", real)
    reads = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert len(reads) == 4, reads          # pin, thread, post; then only the pin for an unknown address
    with sqlite3.connect(relay_state.DATABASE_PATH) as conn:
        for sql in reads:
            plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + sql)) + " "
            assert "SCAN p " not in plan and "SCAN posts" not in plan and "SCAN dm_threads" not in plan, plan

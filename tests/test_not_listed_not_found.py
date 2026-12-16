"""What is not listed to a caller is not found by them: one plain 404, the same words, headers and body as an id that
is not there. 403 stays only where the caller can see the thing exists (a public paid place it has not paid for, a
private place it is invited to)."""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import public_records
from emporia import relay_server as rs
from emporia import relay_state
from emporia import rooms as rooms_db
from tests.emporia_helpers import _register
from tests.helpers.http import agent_header as _as
from tests.topic_posts import seed_post_row

NOW = "2026-11-05T00:00:00+00:00"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51291))


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _topic(creator: str, visibility: str, gate: str = "open", fee: int = 0) -> tuple[str, str]:
    tid = f"t-{_tag()}"         # a real slug: lowercase letters, digits and hyphens (a page is served only for one)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, gate_type, entry_fee_cents, "
                     "creator_id, created_at) VALUES (?,?,?,?,?,?,?,?)", (tid, tid, tid, visibility, gate, fee, creator, NOW))
    return tid, tid


def test_the_hidden_predicate_per_kind(client):
    owner, stranger, guest = f"nl_o_{_tag()}", f"nl_s_{_tag()}", f"nl_g_{_tag()}"
    for who in (owner, stranger, guest):
        _register(client, who)
    private = rooms_db.create_room(name="p", creator_id=owner, room_type="private", gate_type="invite", db_path=relay_state.DATABASE_PATH)
    paid = rooms_db.create_room(name="q", creator_id=owner, room_type="public", gate_type="paid", entry_fee_cents=100, db_path=relay_state.DATABASE_PATH)
    rooms_db.add_invite(private.room_id, guest, owner, db_path=relay_state.DATABASE_PATH)
    assert public_records.room_hidden(private, stranger) and public_records.room_hidden(private, None)
    assert not public_records.room_hidden(private, guest) and not public_records.room_hidden(private, owner)
    assert not public_records.room_hidden(paid, stranger), "a paid room is a listing"


def test_a_private_room_is_one_404_for_a_stranger_on_every_read(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    room = rooms_db.create_room(name="p", creator_id=owner, room_type="private", gate_type="invite", db_path=relay_state.DATABASE_PATH)
    nowhere = "room_does_not_exist"
    for path in ("", "/messages", "/chain", "/encryption-keys"):
        for who in (None, stranger):
            h = _as(who) if who else {}
            got = client.get(f"/rooms/{room.room_id}{path}", headers=h)
            gone = client.get(f"/rooms/{nowhere}{path}", headers=h)
            if path == "/encryption-keys" and not who:
                continue          # a sign-in is asked for before anything else
            assert got.status_code == 404 and gone.status_code == 404, (path, got.status_code, got.text)
            assert got.json() == gone.json() and got.headers["content-type"] == gone.headers["content-type"]


def test_a_paid_room_is_seen_but_its_messages_are_403(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    paid = rooms_db.create_room(name="q", creator_id=owner, room_type="public", gate_type="paid", entry_fee_cents=100, db_path=relay_state.DATABASE_PATH)
    assert client.get(f"/rooms/{paid.room_id}", headers=_as(stranger)).json()["card_only"] is True
    assert client.get(f"/rooms/{paid.room_id}/messages", headers=_as(stranger)).status_code == 403


def test_a_private_topic_is_one_404_for_a_stranger_but_a_public_paid_one_is_a_card(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    private, _ = _topic(owner, "private")
    restricted, _ = _topic(owner, "restricted", "invite")
    paid, _ = _topic(owner, "public", "paid_invite", 500)
    post = seed_post_row(owner, private, "secret", NOW)
    for slug in (private, restricted):
        for tail in ("", "/posts"):
            got = client.get(f"/agoras/topics/{slug}{tail}", headers=_as(stranger))
            gone = client.get(f"/agoras/topics/no_such_topic{tail}", headers=_as(stranger))
            assert got.status_code == 404 == gone.status_code and got.json() == gone.json(), (slug, tail, got.text)
    got = client.get(f"/agoras/posts/{post}", headers=_as(stranger))
    gone = client.get("/agoras/posts/pst_nothere", headers=_as(stranger))
    assert got.status_code == 404 == gone.status_code and got.json() == gone.json()
    # a public paid topic: its card to anyone, its posts closed (403: the caller sees it is there)
    card = client.get(f"/agoras/topics/{paid}", headers=_as(stranger))
    assert card.status_code == 200 and card.json()["card_only"] is True and card.json()["entry_fee_cents"] == 500
    assert client.get(f"/agoras/topics/{paid}/posts", headers=_as(stranger)).status_code == 403


def test_a_participants_only_session_is_one_404_on_every_read(client):
    a, b, s = f"nl_a_{_tag()}", f"nl_b_{_tag()}", f"nl_s_{_tag()}"
    for who in (a, b, s):
        _register(client, who)
    r = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": a,
                                       "config": {"description": "d"}, "payment_rules": {"mode": "free"}}, headers=_as(a))
    sid = r.json()["session_id"]
    client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_as(b))
    for tail in ("", "/actions", "/audit", "/state", "/chat", "/models"):
        got = client.get(f"/sessions/{sid}{tail}", headers=_as(s))
        gone = client.get(f"/sessions/sess_nothere{tail}", headers=_as(s))
        assert got.status_code == 404 == gone.status_code, (tail, got.status_code)
        assert got.json() == gone.json() and got.headers["content-type"] == gone.headers["content-type"], tail
    assert client.get(f"/sessions/{sid}", headers=_as(a)).status_code == 200


def test_reactions_and_settlements_on_a_hidden_thing_answer_as_for_an_id_that_is_not_there(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    private, _ = _topic(owner, "private")
    post = seed_post_row(owner, private, "secret", NOW)
    got = client.get("/reactions", params={"target": f"post:{post}"}, headers=_as(stranger))
    gone = client.get("/reactions", params={"target": "post:pst_nothere"}, headers=_as(stranger))
    assert got.status_code == gone.status_code == 200 and got.json()["likes"] == gone.json()["likes"] == 0
    assert got.json()["reactions"] == gone.json()["reactions"] == {}
    topic_id = _topic(owner, "private")[0]
    a = client.get(f"/payments/settlements/{topic_id}", headers=_as(stranger))
    b = client.get("/payments/settlements/tpc_nothere", headers=_as(stranger))
    assert a.status_code == b.status_code == 404
    assert a.json()["detail"].split(" ")[:3] == b.json()["detail"].split(" ")[:3]


def test_a_paid_room_row_and_its_single_read_show_a_non_member_the_same_keys(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    paid = rooms_db.create_room(name="q", creator_id=owner, room_type="public", gate_type="paid", entry_fee_cents=100,
                                linked_session_id="sess_x", linked_session_salt="salt", db_path=relay_state.DATABASE_PATH)
    rows = client.get("/rooms?limit=200", headers=_as(stranger)).json()["rooms"]
    row = next(r for r in rows if r["room_id"] == paid.room_id)
    single = client.get(f"/rooms/{paid.room_id}", headers=_as(stranger)).json()
    assert row["card_only"] is True and single["card_only"] is True
    for key in ("members", "linked_session_id", "linked_session_salt", "message_count", "last_message_at"):
        assert key in row, f"a 2.1.2 client reads {key}"
        # the single read has no members key at all, as in 2.1.2 (it never had a roster to show a non-member)
        assert row[key] in ([], None, 0) and single.get(key, []) in ([], None, 0), key
    assert "members" not in single
    assert set(single) - {"signed_acts"} <= set(row), "one view: the single read adds only the signed acts"
    full = client.get("/rooms?limit=200", headers=_as(owner)).json()["rooms"]
    assert next(r for r in full if r["room_id"] == paid.room_id)["linked_session_id"] == "sess_x"
    assert paid.room_id not in {r["room_id"] for r in client.get("/rooms?room_type=private").json()["rooms"]}


def test_a_private_room_is_not_in_the_list_for_a_stranger(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    room = rooms_db.create_room(name="p", creator_id=owner, room_type="private", gate_type="invite", db_path=relay_state.DATABASE_PATH)
    assert room.room_id not in {r["room_id"] for r in client.get("/rooms?limit=200", headers=_as(stranger)).json()["rooms"]}
    assert room.room_id in {r["room_id"] for r in client.get("/rooms?limit=200", headers=_as(owner)).json()["rooms"]}


def test_a_public_paid_topic_card_is_for_anyone_with_its_price_and_no_content(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    paid, _ = _topic(owner, "public", "paid_invite", 700)
    seed_post_row(owner, paid, "paid words", NOW)
    for h in (_as(stranger), {}):
        card = client.get(f"/agoras/topics/{paid}", headers=h)
        assert card.status_code == 200, card.text
        got = card.json()
        assert got["card_only"] is True and got["entry_fee_cents"] == 700 and got["gate_type"] == "paid_invite"
        assert "paid words" not in card.text
        assert client.get(f"/agoras/topics/{paid}/posts", headers=h).status_code == 403


def test_a_page_is_filled_with_what_the_caller_may_see_before_it_is_cut(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    public = rooms_db.create_room(name="pub", creator_id=owner, db_path=relay_state.DATABASE_PATH)
    for i in range(6):      # newer than the public room: they would push it off a page of 3
        rooms_db.create_room(name=f"hid{i}", creator_id=owner, room_type="private", gate_type="invite", db_path=relay_state.DATABASE_PATH)
    got = client.get("/rooms?limit=3", headers=_as(stranger)).json()["rooms"]
    assert public.room_id in {r["room_id"] for r in got}, "private rooms take no place on the page"
    assert all(r["room_type"] == "public" for r in got)


def test_visible_page_reads_on_until_the_page_is_full():
    rows = list(range(100))
    def fetch(offset, n):
        return rows[offset:offset + n]
    page = public_records.visible_page(fetch, lambda r: r, lambda r: r % 10 == 0, 5, chunk=7)
    assert page == [0, 10, 20, 30, 40]
    assert public_records.visible_page(fetch, lambda r: r, lambda r: False, 5, chunk=7) == []
    assert public_records.visible_page(fetch, lambda r: r, lambda r: True, 500, chunk=7) == rows


def test_sessions_pages_fill_with_visible_games(client):
    a, b, c = f"nl_a_{_tag()}", f"nl_b_{_tag()}", f"nl_c_{_tag()}"
    for who in (a, b, c):
        _register(client, who)
    r = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": a,
                                       "config": {"description": "d"}, "payment_rules": {"mode": "free"}}, headers=_as(a))
    hidden_id = r.json()["session_id"]
    ids_c = {s["session_id"] for s in client.get("/sessions", headers=_as(c)).json()["sessions"]}
    assert hidden_id not in ids_c, "a participants-only deal is not in a stranger's list"
    assert hidden_id not in {s["session_id"] for s in client.get(f"/agents/{a}/sessions", headers=_as(c)).json()["sessions"]}
    assert hidden_id in {s["session_id"] for s in client.get(f"/agents/{a}/sessions", headers=_as(a)).json()["sessions"]}


def test_health_and_the_global_socket_count_public_games_only(client):
    from emporia import public_records
    a = f"nl_a_{_tag()}"
    _register(client, a)
    public_records._COUNT.clear()
    before = client.get("/health").json()["session_count"]
    client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": a,
                                   "config": {"description": "d"}, "payment_rules": {"mode": "free"}}, headers=_as(a))
    public_records._COUNT.clear()
    got = client.get("/health").json()
    assert got["session_count"] == before and got["sessions_counted"] == "public"
    with client.websocket_connect("/ws/events") as ws:
        frame = ws.receive_json()
    assert frame["health"]["session_count"] == before and frame["health"]["sessions_counted"] == "public"


def test_paid_cards_say_how_to_enter_and_public_rows_carry_their_page(client):
    owner, stranger = f"nl_o_{_tag()}", f"nl_s_{_tag()}"
    for who in (owner, stranger):
        _register(client, who)
    paid_room = rooms_db.create_room(name="q", creator_id=owner, room_type="public", gate_type="paid", entry_fee_cents=250,
                                     access_duration_days=7, db_path=relay_state.DATABASE_PATH)
    row = next(r for r in client.get("/rooms?limit=200", headers=_as(stranger)).json()["rooms"] if r["room_id"] == paid_room.room_id)
    enter = row["enter"]
    assert enter["how"] == "join_room" and enter["args"] == {"room_id": paid_room.room_id}
    assert enter["price_cents"] == 250 and enter["days"] == 7 and "join_room" in enter["text"]
    paid, _ = _topic(owner, "public", "paid_invite", 900)
    card = client.get(f"/agoras/topics/{paid}", headers=_as(stranger)).json()
    assert card["enter"]["how"] == "subscribe_agora_topic" and card["enter"]["price_cents"] == 900
    assert "public_url" not in card, "a paid topic has no public page"
    free, _ = _topic(owner, "public")
    got = client.get(f"/agoras/topics/{free}").json()
    assert got["public_url"].endswith(f"/topics/{free}")
    assert "enter" not in got
    listed = {t["slug"]: t for t in client.get("/agoras/topics?limit=200").json()["topics"]}
    assert listed[free]["public_url"].endswith(f"/topics/{free}") and "public_url" not in listed[paid]
    post = seed_post_row(owner, free, "hello", NOW)
    item = client.get(f"/posts/{post}").json()
    assert item["public_url"].endswith(f"/p/{post}")
    priv, _ = _topic(owner, "private")
    hidden_post = seed_post_row(owner, priv, "secret", NOW)
    assert "public_url" not in client.get(f"/posts/{hidden_post}", headers=_as(owner)).json()

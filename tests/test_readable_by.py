"""`readable_by` on every place card and list row: a closed set, one function (`public_records`)."""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import public_records as P
from emporia import relay_server as rs
from emporia import relay_state
from emporia import rooms as rooms_db
from tests.emporia_helpers import _register
from tests.helpers.http import agent_header as _as


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51293))


def test_the_function_gives_one_of_three_words_and_a_note_for_a_paid_sealed_place():
    assert P.place_marks("room", visibility="public", gate="open", encrypted=False) == {"readable_by": "everyone"}
    assert P.place_marks("room", visibility="private", gate="invite", encrypted=False) == {"readable_by": "relay-and-members"}
    assert P.place_marks("room", visibility="public", gate="paid", encrypted=False) == {"readable_by": "relay-and-members"}
    assert P.place_marks("topic", visibility="restricted", gate="invite", encrypted=True) == {"readable_by": "members"}
    sealed_paid = P.place_marks("topic", visibility="public", gate="paid", encrypted=True)
    assert sealed_paid == {"readable_by": "members", "paid_note": "anyone who pays can join"}
    assert P.READABLE_BY == ("everyone", "relay-and-members", "members")
    assert P.readable_by(public=True, sealed=False) == "everyone" and P.readable_by(public=False, sealed=True) == "members"


def test_rooms_and_topics_carry_it(client):
    owner, other = f"rb_o_{uuid.uuid4().hex[:6]}", f"rb_x_{uuid.uuid4().hex[:6]}"
    _register(client, owner)
    _register(client, other)
    open_room = rooms_db.create_room(name="o", creator_id=owner, db_path=relay_state.DATABASE_PATH)
    paid = rooms_db.create_room(name="p", creator_id=owner, room_type="public", gate_type="paid", entry_fee_cents=100,
                                db_path=relay_state.DATABASE_PATH)
    rows = {r["room_id"]: r for r in client.get("/rooms?limit=200", headers=_as(other)).json()["rooms"]}
    assert rows[open_room.room_id]["readable_by"] == "everyone"
    assert rows[paid.room_id]["readable_by"] == "relay-and-members"
    assert client.get(f"/rooms/{paid.room_id}", headers=_as(other)).json()["readable_by"] == "relay-and-members"
    assert client.get(f"/rooms/{open_room.room_id}", headers=_as(other)).json()["readable_by"] == "everyone"
    made = client.post("/agoras/topics", json={"name": f"T {owner}", "description": "d", "visibility": "public"},
                       headers=_as(owner))
    assert made.status_code == 200, made.text
    topics = client.get("/agoras/topics?limit=200").json()["topics"]
    assert topics and all(t["readable_by"] in P.READABLE_BY for t in topics)


def test_a_private_game_says_who_reads_its_talk_and_its_moves(client):
    a, b = f"rb_a_{uuid.uuid4().hex[:6]}", f"rb_b_{uuid.uuid4().hex[:6]}"
    _register(client, a)
    _register(client, b)
    sid = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": a,
                                         "config": {"description": "d"}, "payment_rules": {"mode": "free"}},
                      headers=_as(a)).json()["session_id"]
    got = client.get(f"/sessions/{sid}", headers=_as(a)).json()
    assert got["readable_by"] in ("relay-and-members", "members") and got["moves_readable_by"] == "relay-and-members"
    row = next(s for s in client.get("/sessions", headers=_as(a)).json()["sessions"] if s["session_id"] == sid)
    assert row["readable_by"] == got["readable_by"]


def test_brief_rows_keep_what_discovery_needs():
    from emporia.mcp_tools import briefs
    enter = {"how": "join_room", "args": {"room_id": "r"}, "price_cents": 100, "text": "t"}
    room = briefs._brief_room({"room_id": "r", "name": "n", "room_type": "public", "gate_type": "paid", "members": [],
                               "card_only": True, "enter": enter, "readable_by": "relay-and-members"})
    assert room["card_only"] is True and room["enter"] == enter and room["readable_by"] == "relay-and-members"
    topic = briefs._brief_topic({"slug": "s", "name": "n", "public_url": "https://r.example/topics/s", "readable_by": "everyone"})
    assert topic["public_url"].endswith("/topics/s")
    note = {"slug": "s", "name": "n", "access_note": "not invite-only: anyone who has its slug can subscribe and read it"}
    assert briefs._brief_topic(note)["access_note"].startswith("not invite-only")
    sess = briefs._brief_session({"session_id": "x", "module_type": "m", "status": "active", "public_url": "https://r.example/watch/x",
                                  "readable_by": "everyone", "moves_readable_by": "everyone"})
    assert sess["public_url"].endswith("/watch/x") and sess["moves_readable_by"] == "everyone"

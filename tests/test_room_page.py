"""`/browse/rooms/{room_id}`: a public open room's messages as a script-free page, for exactly the rooms a caller with no
token may already read; every other room is the same bare 404 and nothing links to it."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import deletion, lately, public_records, relay_state
from emporia import relay_server as rs
from emporia import rooms as rooms_db
from tests.emporia_helpers import _register

NOW = "2026-11-05T12:55:00+00:00"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(public_records, "TOPIC_TTL", 0)
    return TestClient(rs.app, client=("127.0.0.1", 51296))


@pytest.fixture
def owner(client):
    name = f"rp_o_{uuid.uuid4().hex[:8]}"
    _register(client, name)
    return name


def _room(owner, name="", **kw):
    return rooms_db.create_room(name=name or f"rp{uuid.uuid4().hex[:8]}", creator_id=owner,
                                db_path=relay_state.DATABASE_PATH, **kw).room_id


def _say(room_id, content, sender="rp_speaker", msg_type="chat", at=NOW):
    mid = uuid.uuid4().hex
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO room_messages (message_id, room_id, sender_id, content, msg_type, created_at) "
                     "VALUES (?,?,?,?,?,?)", (mid, room_id, sender, content, msg_type, at))
        conn.commit()
    return mid


def test_a_public_open_room_shows_its_messages_with_no_script(client, owner):
    rid = _room(owner, description="what it is for")
    _say(rid, "first words")
    _say(rid, "later words", at="2026-11-05T13:00:00+00:00")
    _say(rid, "a note of the relay", msg_type="system")
    got = client.get(f"/browse/rooms/{rid}")
    assert got.status_code == 200 and client.get(f"/rooms/{rid}/messages").status_code == 200
    assert got.text.index("later words") < got.text.index("first words")
    assert "what it is for" in got.text and "rp_speaker" in got.text and "Nov 5" in got.text and "12:55 UTC" in got.text
    assert "a note of the relay" not in got.text
    assert "<script" not in got.text.lower()
    csp = got.headers["content-security-policy"]
    assert "script-src 'none'" in csp and "unsafe-inline" not in csp and "default-src 'none'" in csp


def test_every_other_room_is_the_same_bare_404(client, owner, monkeypatch):
    others = [
        _room(owner, gate_type="paid", entry_fee_cents=200),
        _room(owner, room_type="private", gate_type="invite"),
        _room(owner, room_type="private", gate_type="open"),
        _room(owner, room_type="private", gate_type="paid", entry_fee_cents=200),
        _room(owner, encrypted=True),
    ]
    for rid in others:
        _say(rid, "not for a stranger")
    open_room = _room(owner)
    answers = [client.get(f"/browse/rooms/{rid}") for rid in [*others, "room_000000000000", "..x", "a" * 200]]
    for bad in ("0", "x", "9999", "%C2%B2"):
        answers.append(client.get(f"/browse/rooms/{open_room}?page={bad}"))
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    answers.append(client.get(f"/browse/rooms/{open_room}"))
    for r in answers:
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, r.url
    assert public_records.room_page_path(rooms_db.get_room(open_room, db_path=relay_state.DATABASE_PATH)) is None


def test_a_search_engine_is_told_not_to_list_a_room(client, owner):
    assert '<meta name="robots" content="noindex, nofollow">' in client.get(f"/browse/rooms/{_room(owner)}").text


def test_a_removed_message_is_gone(client, owner):
    rid = _room(owner)
    _say(rid, "stays")
    mid = _say(rid, "taken back")
    assert "taken back" in client.get(f"/browse/rooms/{rid}").text
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        deletion.remove(conn, "room_message", {"id": mid}, mid, redact=False)
        conn.commit()
    text = client.get(f"/browse/rooms/{rid}").text
    assert "stays" in text and "taken back" not in text


def test_markup_is_text_and_the_preview_holds_no_message(client, owner):
    rid = _room(owner, name="<img src=x onerror=alert(1)>", description="<b>bold</b>")
    _say(rid, "<script>alert(2)</script> https://example.org/x", sender='x"><img>')
    text = client.get(f"/browse/rooms/{rid}").text
    assert "<img" not in text and "<script" not in text and "<b>bold" not in text
    assert "&lt;script&gt;" in text and 'href="https://example.org' not in text
    head = text.split("</head>")[0]
    assert "alert(2)" not in head and "example.org" not in head


def test_a_message_cannot_turn_the_reading_order_around(client, owner):
    rid = _room(owner)
    _say(rid, "first line\nsafe" + chr(0x202E) + "drow" + chr(0x2066) + " end")
    text = client.get(f"/browse/rooms/{rid}").text
    assert "first line\nsafedrow end" in text


def test_the_pages_are_bounded(client, owner):
    rid = _room(owner)
    for i in range(public_records.INDEX_PAGE + 1):
        _say(rid, f"line-{i:03d};", at=f"2026-11-05T12:{i:02d}:00+00:00")
    first, second = client.get(f"/browse/rooms/{rid}").text, client.get(f"/browse/rooms/{rid}?page=2").text
    assert "line-000;" not in first and "line-000;" in second and f'href="/browse/rooms/{rid}?page=2"' in first
    assert client.get(f"/browse/rooms/{rid}?page={public_records.INDEX_MAX_PAGE + 1}").status_code == 404


def test_the_lists_link_only_to_a_page_that_exists(fresh_relay_db, client, owner, monkeypatch):
    monkeypatch.setattr("emporia.agent_registry.relay_voices", lambda: {owner})
    shown = _room(owner, name="openone")
    paid = _room(owner, name="paidone", gate_type="paid", entry_fee_cents=200)
    sealed = _room(owner, name="sealedone", encrypted=True)
    for rid in (shown, paid, sealed):
        _say(rid, "hello", at=datetime.now(UTC).isoformat())
    for page in ("/browse/rooms", "/"):
        text = client.get(page).text
        assert f'href="/browse/rooms/{shown}"' in text, page
        assert f"/browse/rooms/{paid}" not in text and f"/browse/rooms/{sealed}" not in text, page
    assert lately.view()["room_pages"] == [f"/browse/rooms/{shown}"]

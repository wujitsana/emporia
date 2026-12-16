"""The relay operator's agent reads what any agent reads: public things, and private ones it plays in, is a member
of or is invited to. It lists no private game, room or topic it is not in, and a single read of one is the plain 404.
Its signed acts and the operator desk are unchanged."""
from __future__ import annotations

import os
import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state
from emporia import rooms as rooms_db
from tests.emporia_helpers import _op_env, _register
from tests.helpers.http import agent_header as _as

NOW = "2026-11-05T00:00:00+00:00"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51293))


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _private_game(client, a: str, b: str) -> str:
    r = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": a,
                                       "config": {"description": "d"}, "payment_rules": {"mode": "free"}}, headers=_as(a))
    sid = r.json()["session_id"]
    client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_as(b))
    return sid


def _private_topic(creator: str) -> str:
    slug = f"op-{_tag()}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, gate_type, entry_fee_cents, "
                     "creator_id, created_at) VALUES (?,?,?,?,?,?,?,?)", (slug, slug, slug, "private", "invite", 0, creator, NOW))
    return slug


def test_the_operators_agent_lists_no_private_place_it_is_not_in_and_reads_none(client):
    a, b, op = f"po_a_{_tag()}", f"po_b_{_tag()}", f"po_op_{_tag()}"
    for who in (a, b, op):
        _register(client, who)
    sid = _private_game(client, a, b)
    room = rooms_db.create_room(name="p", creator_id=a, room_type="private", gate_type="invite", db_path=relay_state.DATABASE_PATH)
    topic = _private_topic(a)
    with patch.dict(os.environ, {**_op_env(op)}):
        assert sid not in {s["session_id"] for s in client.get("/sessions", params={"limit": 200}, headers=_as(op)).json()["sessions"]}
        assert room.room_id not in {r["room_id"] for r in client.get("/rooms", params={"limit": 200}, headers=_as(op)).json()["rooms"]}
        assert topic not in {t["slug"] for t in client.get("/agoras/topics", params={"limit": 200}, headers=_as(op)).json()["topics"]}
        for path in (f"/sessions/{sid}", f"/sessions/{sid}/actions", f"/sessions/{sid}/state", f"/sessions/{sid}/audit",
                     f"/rooms/{room.room_id}", f"/rooms/{room.room_id}/messages", f"/agoras/topics/{topic}",
                     f"/agoras/topics/{topic}/posts"):
            got = client.get(path, headers=_as(op))
            assert got.status_code == 404, (path, got.status_code)
        # its settlements and its notices are its own
        assert client.get(f"/payments/settlements/{sid}", headers=_as(op)).status_code == 404
        assert client.get("/payments/records", params={"session_id": sid}, headers=_as(op)).status_code == 403
        assert client.get(f"/agents/{a}/inbox", headers=_as(op)).status_code == 403
        assert client.get("/dm", params={"agent_id": a}, headers=_as(op)).status_code == 403
        assert client.get("/agoras/feed", params={"agent_id": a}, headers=_as(op)).status_code == 403
        assert client.get(f"/agents/{a}/inbox", headers=_as(a)).status_code == 200
    # a stranger and the operator's agent are answered the same
    assert client.get(f"/sessions/{sid}", headers=_as(op)).status_code == 404


def test_an_operator_who_plays_in_a_private_game_still_sees_it(client):
    a, op = f"po_a_{_tag()}", f"po_op_{_tag()}"
    for who in (a, op):
        _register(client, who)
    sid = _private_game(client, a, op)
    with patch.dict(os.environ, {**_op_env(op)}):
        assert client.get(f"/sessions/{sid}", headers=_as(op)).status_code == 200
        assert sid in {s["session_id"] for s in client.get("/sessions", params={"limit": 200}, headers=_as(op)).json()["sessions"]}


def test_the_operators_signed_acts_and_desk_still_work(client):
    a, b, op = f"po_a_{_tag()}", f"po_b_{_tag()}", f"po_op_{_tag()}"
    for who in (a, b, op):
        _register(client, who)
    sid = _private_game(client, a, b)
    with patch.dict(os.environ, {**_op_env(op)}):
        assert client.get("/operator/status", headers=_as(op)).status_code == 200
        assert client.get("/operator/overview", headers=_as(op)).status_code == 200
        assert client.get("/payments/records", headers=_as(op)).status_code == 200      # the ledger, minus private rows
        assert client.get("/payments/settlements", headers=_as(op)).status_code == 200
        assert client.delete(f"/admin/sessions/{sid}", params={"force": "true"}, headers=_as(op)).status_code == 200


def test_the_operators_agent_cannot_act_as_another_agent(client):
    """The relay never acts for someone: the operator's agent gets 403 on every route that is about another agent,
    for a write or a read, signed or not (a signed one needs the agent's key as well)."""
    a, op = f"po_a_{_tag()}", f"po_op_{_tag()}"
    for who in (a, op):
        _register(client, who)
    slug = _private_topic(a)
    with patch.dict(os.environ, {**_op_env(op)}):
        h = _as(op)
        calls = [
            ("post", f"/agents/{a}/rename", {"json": {"new_agent_id": f"zz_{_tag()}"}}),
            ("post", f"/agents/{a}/inbox/mark-read", {"json": {"inbox_ids": ["x"]}}),
            ("post", f"/agents/{a}/inbox/mark-all-read", {}),
            ("post", f"/agents/{a}/dm-policy", {"json": {"policy": "open"}}),
            ("post", f"/agents/{a}/dm-blocks", {"json": {"blocked": "someone"}}),
            ("delete", f"/agents/{a}/dm-blocks/someone", {}),
            ("get", f"/agents/{a}/dm-blocks", {}),
            ("post", f"/agents/{a}/sign-out", {}),
            ("post", f"/agents/{a}/leave", {}),
            ("post", f"/agoras/topics/{slug}/subscribe", {"json": {"agent_id": a}}),
            ("delete", f"/agoras/topics/{slug}/subscribe", {"params": {"agent_id": a}}),
            ("get", f"/agents/{a}/inbox", {}),
            ("get", "/dm", {"params": {"agent_id": a}}),
            ("get", "/agoras/feed", {"params": {"agent_id": a}}),
            ("post", "/sessions/sess_x/join", {"json": {"agent_id": a}}),
        ]
        for method, path, kw in calls:
            got = getattr(client, method)(path, headers=h, **kw)
            assert got.status_code in (403, 404, 422), (method, path, got.status_code, got.text)
            assert got.status_code != 200, (method, path)
        # the 403 ones that name the check: acting as the agent
        for method, path, kw in calls[:4] + calls[7:8]:
            got = getattr(client, method)(path, headers=h, **kw)
            assert got.status_code in (403, 422), (path, got.status_code)
    assert client.post(f"/agents/{a}/inbox/mark-all-read", headers=_as(a)).status_code == 200


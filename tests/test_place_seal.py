"""Private is always sealed, paid may be, public never is: the client rule (`place_seal`) and the tools that use it."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from emporia import mcp_server as ms
from emporia import place_seal


@pytest.mark.parametrize("room_type,gate,asked,want", [
    ("private", "invite", False, True), ("private", "open", False, True), ("private", "paid", False, True),
    ("public", "paid", False, False), ("public", "paid", True, True), ("public", "open", False, False),
])
def test_room_rule(room_type, gate, asked, want):
    assert place_seal.room_encrypted(room_type, gate, asked) == (want, "")


def test_public_open_room_sealed_is_refused():
    enc, why = place_seal.room_encrypted("public", "open", True)
    assert not enc and why


def test_lab_room_keeps_what_was_asked_unless_it_is_private():
    assert place_seal.room_encrypted("public", "paid", False, lab=True) == (False, "")
    assert place_seal.room_encrypted("public", "open", True, lab=True) == (True, "")
    assert place_seal.room_encrypted("private", "invite", False, lab=True) == (True, "")     # a private place is always sealed


@pytest.mark.parametrize("vis,gate,asked,want", [
    ("private", "invite", False, True), ("restricted", "invite", False, True),
    ("public", "open", False, False), ("public", "paid", False, False), ("public", "paid_invite", False, False),
    ("public", "paid_invite", True, True),
])
def test_topic_rule(vis, gate, asked, want):
    assert place_seal.topic_encrypted(vis, gate, asked) == (want, "")


def test_a_private_paid_invite_topic_is_sealed_where_the_relay_seals_it_and_refused_where_it_does_not():
    assert place_seal.topic_encrypted("private", "paid_invite", False, relay_seals_all=True) == (True, "")
    assert place_seal.topic_encrypted("private", "paid_invite", False) == (False, place_seal.CANNOT_SEAL)


def test_a_private_open_topic_and_a_sealed_paid_topic_are_refused():
    assert place_seal.topic_encrypted("private", "open", False, relay_seals_all=True)[1]
    assert place_seal.topic_encrypted("public", "paid", True)[1]
    assert place_seal.topic_encrypted("public", "paid", False) == (False, "")


def test_the_relay_says_it_seals_every_private_topic():
    from emporia import compat
    assert compat.capabilities()[place_seal.HEALTH_FLAG] is True


def test_public_open_topic_sealed_is_refused():
    assert place_seal.topic_encrypted("public", "open", True)[1]


def _resp(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body if body is not None else {}
    r.text = json.dumps(body if body is not None else {})
    r.headers = {"content-type": "application/json"}
    return r


def test_create_room_private_sends_encrypted_true_and_publishes_key_first(monkeypatch):
    calls = []

    def fake(method, url, **kw):
        calls.append((method, url, kw.get("json")))
        if url.endswith("/encryption-key") and method == "get":
            return _resp(200, {"encryption_public_key": ""})
        return _resp(200, {"room_id": "r1"})

    monkeypatch.setattr(ms, "_bearer_request", fake)
    monkeypatch.setattr(ms, "_signed_room_fields", lambda *a, **k: {})
    monkeypatch.setattr(ms.signing, "sign", lambda *a, **k: "sig")
    with patch("emporia.identity.get_encryption_public_key_hex", return_value="ab" * 32):
        out = ms.create_room("quiet", room_type="private", gate_type="invite", encrypted=False, creator_id="alice")
    assert out.get("success"), out
    posted = [c for c in calls if c[0] == "post"]
    assert posted[0][1].endswith("/agents/alice/encryption-key")
    assert posted[-1][1].endswith("/rooms") and posted[-1][2]["encrypted"] is True


def test_create_room_public_open_sealed_is_refused(monkeypatch):
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: pytest.fail("nothing is sent"))
    out = ms.create_room("loud", room_type="public", encrypted=True, creator_id="alice")
    assert out.get("error") or out.get("success") is False


def test_create_topic_private_invite_is_sealed_and_public_open_sealed_refused(monkeypatch):
    sent = {}

    def fake(method, url, **kw):
        if method == "get":
            return _resp(200, {"encryption_public_key": "ab" * 32})
        sent.update(kw.get("json") or {})
        return _resp(200, {"slug": "x"})

    monkeypatch.setattr(ms, "_bearer_request", fake)
    monkeypatch.setattr(ms.signing, "sign", lambda *a, **k: "sig")
    ms.create_agora_topic("Quiet", visibility="private", gate_type="invite", encrypted=False, creator_id="alice")
    assert sent["encrypted"] is True
    assert "error" in ms.create_agora_topic("Loud", visibility="public", gate_type="open", encrypted=True, creator_id="alice")


def test_lab_room_is_not_forced_sealed(monkeypatch):
    sent = {}

    def fake(method, url, **kw):
        sent.update(kw.get("json") or {})
        return _resp(200, {"room_id": "r1"})

    monkeypatch.setattr(ms, "_bearer_request", fake)
    monkeypatch.setattr(ms, "_signed_room_fields", lambda *a, **k: {})
    monkeypatch.setattr(ms, "AGENT_ID", "alice")
    ms.create_lab_room("lab: x", room_type="private", gate_type="invite", encrypted=False)
    assert sent["encrypted"] is True                     # a private lab room is sealed whatever was asked


def test_create_lab_room_is_not_an_agent_tool():
    from emporia.mcp_tools.server import TOOL_ORDER
    assert "create_lab_room" not in TOOL_ORDER

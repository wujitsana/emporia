"""A first DM from a linked relay's agent pins that agent's key only once the DM is one this relay
would take: refused by the per-sender rate or by the receiver, it leaves no pin row."""
import hashlib
import json
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient

from emporia import federation_dm as fd
from emporia import relay_server as rs
from emporia import relay_state, wire
from emporia.identity import sign_payload
from emporia.relay_server import app

PEER = "https://pin-order.example"
HOST = "pin-order.example"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51323))


def _record(name: str) -> dict:
    priv = ed25519.Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes_raw().hex()
    enc = hashlib.sha256(f"enc:{name}@{HOST}".encode()).hexdigest()
    at = datetime.now(UTC).isoformat()
    return {"address": f"{name}@{HOST}", "public_key_hex": pub, "stable_id": wire.stable_id_for(pub),
            "key_log": [], "encryption_public_key": enc, "encryption_key_at": at,
            "encryption_key_signature": sign_payload(priv, wire.signed_encryption_key_payload(name, enc, at))}


def _post(client, monkeypatch, record: dict, to_agent: str = "pin_order_target"):
    async def peer(_request, _body):
        return PEER
    monkeypatch.setattr(fd, "verified_peer", peer)
    body = {"from_address": record["address"], "to_agent": to_agent, "thread_id": "dmx_" + "a" * 20,
            "content": "x", "msg_type": "message", "nonce": "a" * 32, "signature": "b" * 128, "sender": record}
    return client.post("/federation/v1/dm", content=json.dumps(body))


def _pins(address: str) -> int:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM remote_agents WHERE address = ?", (address,)).fetchone()[0]


def test_a_dm_refused_by_the_sender_rate_pins_nothing(client, monkeypatch):
    rec = _record("pin_rate")
    real = rs.AGENT_REGISTRY.check_rate_limit
    monkeypatch.setattr(rs.AGENT_REGISTRY, "check_rate_limit",
                        lambda key, limit=None: False if key.startswith("remote:") else real(key, limit))
    assert _post(client, monkeypatch, rec).status_code == 429
    assert _pins(rec["address"]) == 0


def test_a_dm_refused_by_the_receiver_pins_nothing(client, monkeypatch):
    rec = _record("pin_norecv")
    monkeypatch.setattr(rs.AGENT_REGISTRY, "is_authorized", lambda _a: False)     # no such agent here
    assert _post(client, monkeypatch, rec).status_code == 404
    assert _pins(rec["address"]) == 0
    monkeypatch.setattr(rs.AGENT_REGISTRY, "is_authorized", lambda _a: True)
    monkeypatch.setattr(fd, "accepts", lambda _a: False)                          # takes no DMs from other relays
    assert _post(client, monkeypatch, rec).status_code == 404
    assert _pins(rec["address"]) == 0


def test_a_sender_its_relay_cannot_speak_for_pins_nothing(client, monkeypatch):
    rec = _record("pin_foreign")
    rec["address"] = "pin_foreign@elsewhere.example"
    assert _post(client, monkeypatch, rec).status_code == 403
    assert _pins(rec["address"]) == 0


def test_a_dm_the_receiver_would_take_but_that_is_not_sealed_pins_nothing(client, monkeypatch):
    """Review 12-20 (L10): the message is checked before the pin too. The DM that is taken, and pins, is in
    tests/test_review_1220_agent_relay.py."""
    rec = _record("pin_ok")
    monkeypatch.setattr(rs.AGENT_REGISTRY, "is_authorized", lambda _a: True)
    monkeypatch.setattr(fd, "accepts", lambda _a: True)
    r = _post(client, monkeypatch, rec)
    assert r.status_code == 400, r.text                   # the fake envelope
    assert _pins(rec["address"]) == 0


def _block(receiver: str, blocked: str, stable_id: str = "") -> None:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO dm_blocks (agent_id, blocked, created_at, blocked_stable_id) "
                     "VALUES (?,?,?,?)", (receiver, blocked.lower(), datetime.now(UTC).isoformat(), stable_id))


def test_a_dm_from_a_sender_the_receiver_blocked_pins_nothing(client, monkeypatch):
    monkeypatch.setattr(rs.AGENT_REGISTRY, "is_authorized", lambda _a: True)
    monkeypatch.setattr(fd, "accepts", lambda _a: True)
    by_name = _record("pin_blocked_name")
    _block("pin_order_target", by_name["address"])
    assert _post(client, monkeypatch, by_name).status_code == 404
    assert _pins(by_name["address"]) == 0
    # blocked by identity (the agent was renamed): the same refusal, no pin
    by_id = _record("pin_blocked_id")
    _block("pin_order_target", "someone_else@" + HOST, by_id["stable_id"])
    assert _post(client, monkeypatch, by_id).status_code == 404
    assert _pins(by_id["address"]) == 0
